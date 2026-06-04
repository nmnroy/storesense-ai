"""Session-level aggregation — the single source of truth behind /metrics,
/funnel, /heatmap, /demographics and /queue.

The prescribed event schema splits identity across families: entry/exit are keyed
on `id_token` (a person, from Re-ID); zone/queue are keyed on `track_id` (a
per-camera track). We therefore count each funnel stage in its natural unit and
bridge them only where required:

  * unique_visitors / demographics / groups  -> distinct non-staff id_token
  * zone visits + dwell                        -> distinct (camera_id, track_id)
  * billing queue + wait/abandonment           -> QueueEvent rows
  * conversion                                 -> greedy basket -> billing-track
                                                  match within a time window
                                                  (converted <= baskets, always)

Staff are excluded cleanly from entry-based metrics (entry/exit carry is_staff),
and from track-based metrics via the TrackIdentity side-channel map when present
(track -> id_token -> is_staff).

One store / one day is tiny, so we fetch the window once and aggregate in Python
for clarity and testability. At fleet scale this pushes into SQL rollups — see
DESIGN.md > Scaling.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Event, PosTransaction, QueueEvent, TrackIdentity
from app.store_config import StoreConfig
from app.tz import to_naive_utc


@dataclass
class ZoneAgg:
    visits: int = 0
    dwell_s: list[float] = field(default_factory=list)

    @property
    def avg_dwell_s(self) -> float:
        return round(sum(self.dwell_s) / len(self.dwell_s), 1) if self.dwell_s else 0.0


@dataclass
class SessionAggregate:
    store_id: str
    visitors: set[str] = field(default_factory=set)        # non-staff id_tokens
    entered: set[str] = field(default_factory=set)
    browsed: set[tuple] = field(default_factory=set)       # (camera_id, track_id)
    queued: set[tuple] = field(default_factory=set)
    converted: set[tuple] = field(default_factory=set)
    zones: dict[str, ZoneAgg] = field(default_factory=dict)
    # queue stats
    current_queue_depth: int = 0
    avg_wait_s: float = 0.0
    p90_wait_s: float = 0.0
    avg_queue_position: float = 0.0
    queue_completed: int = 0
    queue_abandoned: int = 0
    # demographics / groups
    gender_dist: dict[str, int] = field(default_factory=dict)
    age_bucket_dist: dict[str, int] = field(default_factory=dict)
    face_hidden: int = 0
    grouped_tokens: set[str] = field(default_factory=set)
    group_sizes: list[int] = field(default_factory=list)
    groups: set[str] = field(default_factory=set)
    # pos
    baskets: int = 0
    gmv_inr: float = 0.0
    top_brands: list = field(default_factory=list)
    # staff filtering + re-entry (real, derived from entry/exit events)
    staff_events: int = 0
    customer_events: int = 0
    entry_counts: dict[str, int] = field(default_factory=dict)  # id_token -> #entries

    @property
    def unique_visitors(self) -> int:
        return len(self.visitors)

    @property
    def staff_exclusion_rate(self) -> float:
        tot = self.staff_events + self.customer_events
        return round(self.staff_events / tot, 4) if tot else 0.0

    @property
    def re_entries(self) -> int:
        return sum(max(0, c - 1) for c in self.entry_counts.values())

    @property
    def returning_visitors(self) -> int:
        return sum(1 for c in self.entry_counts.values() if c > 1)

    @property
    def re_entry_rate(self) -> float:
        return round(self.returning_visitors / self.unique_visitors, 4) if self.unique_visitors else 0.0

    @property
    def conversion_rate(self) -> float:
        return round(len(self.converted) / self.unique_visitors, 4) if self.unique_visitors else 0.0

    @property
    def total_queue(self) -> int:
        return self.queue_completed + self.queue_abandoned

    @property
    def abandonment_rate(self) -> float:
        return round(self.queue_abandoned / self.total_queue, 4) if self.total_queue else 0.0

    @property
    def grouped_visitor_share(self) -> float:
        return round(len(self.grouped_tokens) / self.unique_visitors, 4) if self.unique_visitors else 0.0

    @property
    def avg_group_size(self) -> float:
        return round(sum(self.group_sizes) / len(self.group_sizes), 2) if self.group_sizes else 0.0

    @property
    def face_hidden_pct(self) -> float:
        return round(self.face_hidden / self.unique_visitors, 4) if self.unique_visitors else 0.0


async def fetch_events(session, store_id, start, end) -> list[Event]:
    res = await session.execute(
        select(Event).where(
            Event.store_id == store_id,
            Event.event_ts >= to_naive_utc(start), Event.event_ts < to_naive_utc(end))
        .order_by(Event.event_ts))
    return list(res.scalars().all())


async def fetch_queue_events(session, store_id, start, end) -> list[QueueEvent]:
    res = await session.execute(
        select(QueueEvent).where(
            QueueEvent.store_id == store_id,
            QueueEvent.queue_join_ts >= to_naive_utc(start),
            QueueEvent.queue_join_ts < to_naive_utc(end))
        .order_by(QueueEvent.queue_join_ts))
    return list(res.scalars().all())


async def fetch_baskets(session, store_id, start, end) -> list[PosTransaction]:
    res = await session.execute(
        select(PosTransaction).where(
            PosTransaction.store_id == store_id,
            PosTransaction.timestamp >= to_naive_utc(start),
            PosTransaction.timestamp < to_naive_utc(end))
        .order_by(PosTransaction.timestamp))
    return list(res.scalars().all())


async def fetch_identity(session, store_id) -> dict[tuple, str]:
    res = await session.execute(
        select(TrackIdentity).where(TrackIdentity.store_id == store_id))
    return {(r.camera_id, r.track_id): r.id_token for r in res.scalars().all()}


def _p90(values: list[float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = max(0, math.ceil(0.9 * len(s)) - 1)
    return round(float(s[idx]), 1)


async def aggregate(session: AsyncSession, cfg: StoreConfig, store_id: str,
                    start: datetime, end: datetime) -> SessionAggregate:
    settings = get_settings()
    events = await fetch_events(session, store_id, start, end)
    queue_events = await fetch_queue_events(session, store_id, start, end)
    baskets = await fetch_baskets(session, store_id, start, end)
    track_to_token = await fetch_identity(session, store_id)

    agg = SessionAggregate(store_id=store_id)
    billing_zones = cfg.billing_zones
    revenue_zones = set(cfg.revenue_zones)
    excluded = cfg.excluded_zones

    # staff id_tokens come from entry/exit; staff tracks via the identity bridge
    staff_tokens: set[str] = set()
    for ev in events:
        if ev.event_type in ("entry", "exit") and ev.is_staff and ev.id_token:
            staff_tokens.add(ev.id_token)

    def track_is_staff(camera_id, track_id) -> bool:
        tok = track_to_token.get((camera_id, track_id))
        return tok in staff_tokens if tok else False

    # ── entry/exit: visitors, demographics, groups ───────────────────────────
    seen_token: set[str] = set()
    for ev in events:
        if ev.event_type not in ("entry", "exit"):
            continue
        if ev.is_staff or (ev.id_token and ev.id_token in staff_tokens):
            agg.staff_events += 1
            continue
        tok = ev.id_token
        if not tok:
            continue
        agg.customer_events += 1
        agg.visitors.add(tok)
        if ev.event_type == "entry":
            agg.entered.add(tok)
            agg.entry_counts[tok] = agg.entry_counts.get(tok, 0) + 1
        if tok in seen_token:
            continue
        seen_token.add(tok)
        # demographics counted once per person
        g = (ev.gender or "unknown")
        agg.gender_dist[g] = agg.gender_dist.get(g, 0) + 1
        ab = (ev.age_bucket or "unknown")
        agg.age_bucket_dist[ab] = agg.age_bucket_dist.get(ab, 0) + 1
        if ev.is_face_hidden:
            agg.face_hidden += 1
        if ev.group_id:
            agg.grouped_tokens.add(tok)
            agg.groups.add(ev.group_id)
            if ev.group_size:
                agg.group_sizes.append(int(ev.group_size))

    # ── zone events: browsed set + dwell (enter/exit delta per track/zone) ────
    # pair zone_entered with the next zone_exited for the same (camera,track,zone)
    open_enter: dict[tuple, datetime] = {}
    for ev in events:
        if ev.event_type not in ("zone_entered", "zone_exited"):
            continue
        if not ev.zone_id or ev.zone_id in excluded:
            continue
        cam, trk = ev.camera_id, ev.track_id
        if track_is_staff(cam, trk):
            continue
        is_revenue = (ev.is_revenue_zone is True) or (ev.zone_id in revenue_zones)
        key = (cam, trk, ev.zone_id)
        if ev.event_type == "zone_entered":
            if is_revenue:
                agg.browsed.add((cam, trk))
                za = agg.zones.setdefault(ev.zone_id, ZoneAgg())
                za.visits += 1
            open_enter[key] = ev.event_ts
        else:  # zone_exited
            enter_ts = open_enter.pop(key, None)
            if is_revenue and enter_ts is not None:
                dwell = (ev.event_ts - enter_ts).total_seconds()
                if dwell >= 0:
                    agg.zones.setdefault(ev.zone_id, ZoneAgg()).dwell_s.append(dwell)

    # ── queue events: queued set + wait/abandonment + live depth ──────────────
    waits, positions = [], []
    intervals: list[tuple] = []   # (track_key, join, exit) for conversion
    for q in queue_events:
        cam, trk = q.camera_id, q.track_id
        if track_is_staff(cam, trk):
            continue
        tk = (cam, trk)
        agg.queued.add(tk)
        if q.abandoned:
            agg.queue_abandoned += 1
        else:
            agg.queue_completed += 1
        waits.append(int(q.wait_seconds or 0))
        positions.append(int(q.queue_position_at_join or 0))
        intervals.append((tk, q.queue_join_ts, q.queue_exit_ts))

    if waits:
        agg.avg_wait_s = round(sum(waits) / len(waits), 1)
        agg.p90_wait_s = _p90([float(w) for w in waits])
    if positions:
        agg.avg_queue_position = round(sum(positions) / len(positions), 2)
    # live depth = concurrency at the most recent queue join
    if intervals:
        last_join = max(j for _, j, _ in intervals)
        agg.current_queue_depth = sum(
            1 for _, j, x in intervals if j <= last_join <= x)

    # ── conversion: greedy basket -> billing-track within the window ──────────
    # Each basket converts AT MOST one track (the one whose billing interval is
    # closest to, and overlaps, [basket - window, basket]); a track is consumed
    # once. Guarantees converted <= baskets (a naive overlap match over-counts).
    window = timedelta(seconds=settings.conversion_window_s)
    agg.baskets = len(baskets)
    agg.gmv_inr = round(sum(float(b.basket_value_inr or 0) for b in baskets), 2)
    agg.top_brands = _top_brands(baskets)
    assigned: set[tuple] = set()
    for b in sorted(baskets, key=lambda x: x.timestamp):
        bt = to_naive_utc(b.timestamp)
        best_tk, best_gap = None, None
        for tk, j, x in intervals:
            if tk in assigned:
                continue
            # billing presence overlaps the window ending at the basket time
            if x < bt - window or j > bt:
                continue
            gap = abs((bt - min(x, bt)).total_seconds())
            if best_gap is None or gap < best_gap:
                best_tk, best_gap = tk, gap
        if best_tk is not None:
            assigned.add(best_tk)
            agg.converted.add(best_tk)

    return agg


def _top_brands(baskets, limit: int = 5) -> list:
    from app.models import BrandGmv
    gmv: dict[str, float] = {}
    cnt: dict[str, int] = {}
    for b in baskets:
        if not b.top_brand:
            continue
        gmv[b.top_brand] = gmv.get(b.top_brand, 0.0) + float(b.basket_value_inr or 0)
        cnt[b.top_brand] = cnt.get(b.top_brand, 0) + 1
    ranked = sorted(gmv.items(), key=lambda kv: kv[1], reverse=True)[:limit]
    return [BrandGmv(brand=br, gmv_inr=round(v, 2), baskets=cnt[br]) for br, v in ranked]
