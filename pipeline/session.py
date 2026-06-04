"""Session state machine: time-ordered detections -> prescribed-schema events.

Consumes Detection records (already assigned a global id_token by the Re-ID layer
and time-sorted across cameras) and emits the three event families:

  entry / exit                  -> threshold crossings on an entry camera
  zone_entered / zone_exited    -> revenue/zone transitions on zone cameras
  queue_completed / queue_abandoned -> a billing-zone visit, closed with a served
                                  heuristic (wait >= served_min => completed)

Staff are finalised in a pre-pass over all detections and excluded by the
`is_staff` flag, never silently dropped. Groups are assigned in a pre-pass
(entries within `group_window_s` on the same entry camera share a group_id).
Demographics come from a pluggable provider keyed on id_token.

Pure Python + the geometry module: NO CV deps, so it is unit-tested with
synthetic detections.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from pipeline.events_schema import build_entry_exit, build_queue, build_zone
from pipeline.geometry import Point, crossing_direction, side_of_line
from pipeline.staff import StaffEvidence
from pipeline.zones import ResolvedZone


@dataclass
class Detection:
    global_id: str                 # id_token (person identity, from Re-ID)
    track_id: int                  # per-camera ByteTrack id
    camera_id: str
    role: str                      # entry | zone | billing (entrance/floor legacy)
    ts: datetime
    foot: Point                    # normalised foot point
    zone: ResolvedZone | None
    conf: float = 0.9
    uniform_score: float | None = None
    staff_only_cam: bool = False


@dataclass
class _VisitState:
    inside: bool = False
    visited: bool = False
    current_zone: ResolvedZone | None = None
    zone_enter_ts: datetime | None = None
    zone_cam: str | None = None
    zone_track: int = 0
    hot_sum: tuple = (0.0, 0.0)
    hot_n: int = 0
    in_billing: bool = False
    bill_join_ts: datetime | None = None
    bill_last_ts: datetime | None = None
    bill_position: int = 0
    last_entrance_foot: Point | None = None


class _NoDemo:
    def result(self, _):
        return {"gender": None, "age": None, "age_bucket": "unknown",
                "is_face_hidden": False}


class SessionManager:
    def __init__(self, store_id: str, threshold_cfg: dict, *, demo_provider=None,
                 group_window_s: float = 4.0, served_min_dwell_s: float = 20.0,
                 low_conf: float = 0.45, reentry_min_gap_s: float = 20.0):
        self.store_id = store_id
        self.threshold = threshold_cfg or {}
        self.demo = demo_provider or _NoDemo()
        self.group_window_s = group_window_s
        self.served_min_dwell_s = served_min_dwell_s
        self.low_conf = low_conf
        self.reentry_min_gap_s = reentry_min_gap_s
        self.events: list[dict] = []
        self.state: dict[str, _VisitState] = {}
        self.staff: dict[str, bool] = {}
        self.group_of: dict[str, tuple] = {}
        self._billing_now: set[str] = set()
        self._last_exit_ts: dict[str, datetime] = {}

    # ── staff pre-pass ─────────────────────────────────────────────────────
    def finalize_staff(self, detections: list[Detection]) -> dict[str, bool]:
        ev: dict[str, StaffEvidence] = {}
        dwell_accum: dict[str, list[datetime]] = {}
        for d in detections:
            e = ev.setdefault(d.global_id, StaffEvidence())
            if d.staff_only_cam or (d.zone and d.zone.zone_type == "BOH"):
                e.backroom_seen = True
            if d.uniform_score is not None:
                e.add_uniform(d.uniform_score)
            if d.zone and d.zone.billing:
                dwell_accum.setdefault(d.global_id, []).append(d.ts)
        for gid, e in ev.items():
            times = sorted(dwell_accum.get(gid, []))
            if len(times) >= 2:
                e.billing_dwell_s = (times[-1] - times[0]).total_seconds()
            self.staff[gid] = e.is_staff()
        return self.staff

    # ── group pre-pass ─────────────────────────────────────────────────────
    def assign_groups(self, detections: list[Detection]):
        first: dict[str, tuple] = {}     # id_token -> (camera_id, ts)
        for d in detections:
            if d.role in ("entry", "entrance") and d.global_id not in first:
                first[d.global_id] = (d.camera_id, d.ts)
        # cluster by entry camera + arrival within window
        used: set[str] = set()
        items = sorted(first.items(), key=lambda kv: kv[1][1])
        for tok, (cam, ts) in items:
            if tok in used or self.staff.get(tok):
                continue
            members = [tok]
            for tok2, (cam2, ts2) in items:
                if tok2 == tok or tok2 in used or self.staff.get(tok2):
                    continue
                if cam2 == cam and 0 <= (ts2 - ts).total_seconds() <= self.group_window_s:
                    members.append(tok2)
            if len(members) >= 2:
                gid = f"G_{uuid.uuid4().hex[:8]}"
                for m in members:
                    self.group_of[m] = (gid, len(members))
                    used.add(m)
            else:
                used.add(tok)

    def _demo(self, tok):
        return self.demo.result(tok)

    def _hotspot(self, st) -> tuple:
        if st.hot_n == 0:
            return (0.5, 0.5)
        return (st.hot_sum[0] / st.hot_n, st.hot_sum[1] / st.hot_n)

    # ── main pass ──────────────────────────────────────────────────────────
    def process(self, detections: list[Detection]) -> list[dict]:
        self.finalize_staff(detections)
        self.assign_groups(detections)
        line = self.threshold.get("line")
        a = b = None
        inside_sign = 1.0
        if line:
            a, b = tuple(line[0]), tuple(line[1])
            ip = self.threshold.get("inside_point")
            if ip is None:
                ip = (0.0, 0.5) if self.threshold.get("inside_side", "left") == "left" \
                    else (1.0, 0.5)
            inside_sign = side_of_line(tuple(ip), a, b) or 1.0

        for d in detections:
            st = self.state.setdefault(d.global_id, _VisitState())
            if d.role in ("entry", "entrance") and line:
                if st.last_entrance_foot is not None:
                    if crossing_direction(st.last_entrance_foot, d.foot, a, b) != 0:
                        inbound = (side_of_line(d.foot, a, b) > 0) == (inside_sign > 0)
                        self._handle_threshold(d, inbound)
                st.last_entrance_foot = d.foot
            if d.role in ("zone", "floor", "billing") and d.zone and not d.zone.excluded:
                self._handle_zone(d)

        self._flush_open(detections)
        return self.events

    def _emit_entry_exit(self, d: Detection, kind: str):
        g = self.group_of.get(d.global_id)
        self.events.append(build_entry_exit(
            kind, id_token=d.global_id, store_id=self.store_id,
            camera_id=d.camera_id, ts=d.ts, is_staff=self.staff.get(d.global_id, False),
            demo=self._demo(d.global_id),
            group_id=g[0] if g else None, group_size=g[1] if g else None))

    def _handle_threshold(self, d: Detection, inbound: bool):
        st = self.state[d.global_id]
        if inbound and not st.inside:
            st.inside = True
            st.visited = True
            self._emit_entry_exit(d, "entry")   # re-entry collapses to entry per schema
        elif not inbound and st.inside:
            st.inside = False
            self._last_exit_ts[d.global_id] = d.ts
            self._close_zone(d)
            self._emit_entry_exit(d, "exit")

    def _handle_zone(self, d: Detection):
        st = self.state[d.global_id]
        zone = d.zone
        if st.current_zone is None or st.current_zone.zone_id != zone.zone_id:
            self._close_zone(d)
            st.current_zone = zone
            st.zone_enter_ts = d.ts
            st.zone_cam = d.camera_id
            st.zone_track = d.track_id
            st.hot_sum = (d.foot[0], d.foot[1])
            st.hot_n = 1
            if not zone.billing:
                self.events.append(build_zone(
                    "zone_entered", track_id=d.track_id, store_id=self.store_id,
                    camera_id=d.camera_id, zone=zone, ts=d.ts,
                    hotspot=d.foot, demo=self._demo(d.global_id)))
            else:
                st.in_billing = True
                st.bill_join_ts = d.ts
                st.bill_last_ts = d.ts
                self._billing_now.add(d.global_id)
                st.bill_position = len(self._billing_now)
        else:
            st.hot_sum = (st.hot_sum[0] + d.foot[0], st.hot_sum[1] + d.foot[1])
            st.hot_n += 1
            if st.in_billing and st.current_zone and st.current_zone.billing:
                st.bill_last_ts = d.ts

    def _close_zone(self, d: Detection):
        st = self.state[d.global_id]
        zone = st.current_zone
        if zone is None or st.zone_enter_ts is None:
            return
        hotspot = self._hotspot(st)
        # attribute the close to the camera/track that OWNED the zone, not to
        # whatever detection (e.g. an exit crossing) happened to trigger it.
        cam, trk = st.zone_cam or d.camera_id, st.zone_track
        if zone.billing:
            # measure the queue to the LAST billing frame (when they left the
            # queue), not to whatever later event triggered the close.
            exit_ts = st.bill_last_ts or d.ts
            wait = int((exit_ts - st.bill_join_ts).total_seconds())
            abandoned = wait < self.served_min_dwell_s
            self.events.append(build_queue(
                store_id=self.store_id, camera_id=cam, zone=zone,
                track_id=trk, join_ts=st.bill_join_ts, exit_ts=exit_ts,
                wait_seconds=max(wait, 0), position=st.bill_position,
                abandoned=abandoned, hotspot=hotspot, demo=self._demo(d.global_id)))
            st.in_billing = False
            self._billing_now.discard(d.global_id)
        else:
            self.events.append(build_zone(
                "zone_exited", track_id=trk, store_id=self.store_id,
                camera_id=cam, zone=zone, ts=d.ts,
                hotspot=hotspot, demo=self._demo(d.global_id)))
        st.current_zone = None
        st.zone_enter_ts = None
        st.hot_sum = (0.0, 0.0)
        st.hot_n = 0

    def _flush_open(self, detections: list[Detection]):
        if not detections:
            return
        last = detections[-1]
        for gid, st in list(self.state.items()):
            if st.current_zone is not None and st.zone_enter_ts is not None:
                d = Detection(global_id=gid, track_id=st.zone_track,
                              camera_id=st.zone_cam or "-", role="zone", ts=last.ts,
                              foot=(0.5, 0.5), zone=st.current_zone, conf=0.5)
                self._close_zone(d)
