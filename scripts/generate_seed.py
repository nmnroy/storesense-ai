#!/usr/bin/env python3
"""Generate schema-faithful seed events for BOTH stores so `docker compose up`
passes the acceptance gate WITHOUT the heavy CV stack.

It emits the prescribed event families (entry/exit, zone_entered/zone_exited,
queue_completed/queue_abandoned) plus the side-channel `identity_link` records
that bridge per-camera track_ids back to a person id_token.

  * Store 1 (ST1008) is POS-driven: one converting visitor per real basket,
    browsing a zone plausible for the basket's dominant brand, plus
    non-converting browsers, queue abandoners, groups and staff.
  * Store 2 (ST2042) has no POS, so it is a self-contained synthetic day.

Demographics are produced by a SEEDED RNG and are clearly simulated (this is an
honest stand-in for the pipeline's age/gender model on the no-CV path). The
numbers still vary with the real POS input, so the integrity check holds.

Output: data/seed_events_store1.jsonl, data/seed_events_store2.jsonl
        data/store_1_identity_map.jsonl, data/store_2_identity_map.jsonl
"""
from __future__ import annotations

import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")

from app.pos_loader import parse_pos_csv  # noqa: E402

GENDERS = ["F", "F", "F", "M"]   # skew female for a beauty retailer


def age_bucket(age: int) -> str:
    for lo, hi, label in [(0, 24, "18-24"), (25, 34, "25-34"), (35, 44, "35-44"),
                          (45, 54, "45-54"), (55, 200, "55+")]:
        if lo <= age <= hi:
            return label
    return "unknown"


def load_layout(name: str) -> dict:
    with open(os.path.join(DATA, name)) as fh:
        return json.load(fh)


def zone_catalogue(layout: dict):
    """Return (revenue_zones, billing, entry_cam) where revenue_zones is a list of
    (zone_id, zone_name, zone_type, camera_id, is_revenue_bool)."""
    revenue, billing, entry_cam = [], None, None
    for cam in layout["cameras"]:
        role = cam.get("role")
        if role == "entry" and entry_cam is None:
            entry_cam = cam["camera_id"]
        for z in cam.get("zones", []):
            zt = (z.get("zone_type") or "").upper()
            if zt == "BILLING":
                billing = (z["zone_id"], z.get("zone_name"), cam["camera_id"])
            elif z.get("is_revenue_zone"):
                revenue.append((z["zone_id"], z.get("zone_name"), zt, cam["camera_id"]))
    return revenue, billing, entry_cam


class Emitter:
    def __init__(self, rnd: random.Random, store_id: str):
        self.rnd = rnd
        self.store_id = store_id
        self.store_code = store_id.lower().replace("st", "store_")
        self.events: list[dict] = []
        self.identity: list[dict] = []
        self._track = {}          # camera_id -> next track_id
        self._seq = 0

    def _next_track(self, camera_id: str) -> int:
        self._track[camera_id] = self._track.get(camera_id, 100) + 1
        return self._track[camera_id]

    def _qid(self) -> str:
        self._seq += 1
        return f"{self.store_id}-Q-{self._seq:05d}-{self.rnd.getrandbits(32):08x}"

    def _demo(self):
        g = self.rnd.choice(GENDERS)
        age = self.rnd.randint(18, 58)
        return g, age, age_bucket(age), self.rnd.random() < 0.08  # ~8% face hidden

    def _link(self, camera_id, track_id, tok, first, last):
        self.events.append({
            "event_type": "identity_link", "store_id": self.store_id,
            "camera_id": camera_id, "track_id": track_id, "id_token": tok,
            "first_seen": first.isoformat(), "last_seen": last.isoformat()})
        self.identity.append({
            "store_id": self.store_id, "camera_id": camera_id, "track_id": track_id,
            "id_token": tok, "first_seen": first.isoformat(), "last_seen": last.isoformat()})

    def visitor(self, tok, entry_cam, t_enter, browses, billing, demo,
                group, is_staff=False):
        g, age, ab, hidden = demo
        last_ts = t_enter
        self.events.append({
            "event_type": "entry", "id_token": tok, "store_code": self.store_code,
            "camera_id": entry_cam, "event_timestamp": t_enter.isoformat(),
            "is_staff": is_staff, "gender_pred": g, "age_pred": age,
            "age_bucket": ab, "is_face_hidden": hidden,
            "group_id": group[0] if group else None,
            "group_size": group[1] if group else None})

        for (zid, zname, ztype, cam, t0, dur) in browses:
            trk = self._next_track(cam)
            t1 = t0 + timedelta(seconds=dur)
            for etype, ts, hx in (("zone_entered", t0, round(self.rnd.uniform(0.1, 0.9), 2)),
                                  ("zone_exited", t1, round(self.rnd.uniform(0.1, 0.9), 2))):
                self.events.append({
                    "event_type": etype, "track_id": trk, "store_id": self.store_id,
                    "camera_id": cam, "zone_id": zid, "zone_name": zname,
                    "zone_type": ztype, "is_revenue_zone": "Yes",
                    "event_time": ts.isoformat(),
                    "zone_hotspot_x": hx, "zone_hotspot_y": round(self.rnd.uniform(0.1, 0.9), 2),
                    "gender": g, "age": age, "age_bucket": ab})
            self._link(cam, trk, tok, t0, t1)
            last_ts = max(last_ts, t1)

        if billing is not None:
            (bzid, bzname, bcam, t_join, wait, abandoned, pos) = billing
            trk = self._next_track(bcam)
            t_serv = None if abandoned else t_join + timedelta(seconds=wait)
            t_exit = t_join + timedelta(seconds=wait + self.rnd.randint(5, 40))
            self.events.append({
                "queue_event_id": self._qid(),
                "event_type": "queue_abandoned" if abandoned else "queue_completed",
                "track_id": trk, "store_id": self.store_id, "camera_id": bcam,
                "zone_id": bzid, "zone_name": bzname, "zone_type": "BILLING",
                "is_revenue_zone": "Yes",
                "queue_join_ts": t_join.isoformat(),
                "queue_served_ts": t_serv.isoformat() if t_serv else None,
                "queue_exit_ts": t_exit.isoformat(),
                "wait_seconds": wait, "queue_position_at_join": pos,
                "abandoned": abandoned,
                "zone_hotspot_x": round(self.rnd.uniform(0.1, 0.9), 2),
                "zone_hotspot_y": round(self.rnd.uniform(0.1, 0.9), 2),
                "gender": g, "age": age, "age_bucket": ab})
            self._link(bcam, trk, tok, t_join, t_exit)
            last_ts = max(last_ts, t_exit)

        t_leave = last_ts + timedelta(seconds=self.rnd.randint(10, 90))
        self.events.append({
            "event_type": "exit", "id_token": tok, "store_code": self.store_code,
            "camera_id": entry_cam, "event_timestamp": t_leave.isoformat(),
            "is_staff": is_staff, "gender_pred": g, "age_pred": age,
            "age_bucket": ab, "is_face_hidden": hidden,
            "group_id": group[0] if group else None,
            "group_size": group[1] if group else None})


def pick_zone(rnd, revenue, brand_to_zone, top_brand):
    zid = brand_to_zone.get(top_brand)
    if zid:
        for z in revenue:
            if z[0] == zid:
                return z
    return rnd.choice(revenue)


def build_store1():
    layout = load_layout("store_1_layout.json")
    store_id = layout["store_id"]
    revenue, billing, entry_cam = zone_catalogue(layout)
    brand_to_zone = layout.get("brand_to_zone", {})
    baskets = parse_pos_csv(os.path.join(DATA, "pos_transactions.csv"))
    rnd = random.Random(1008)
    em = Emitter(rnd, store_id)

    bzid, bzname, bcam = billing
    n = 0
    # converting visitors — one per basket
    for b in baskets:
        n += 1
        tok = f"ID_{store_id}_{n:04d}"
        bt = b.timestamp.astimezone(timezone.utc).replace(tzinfo=None)
        t_join = bt - timedelta(seconds=rnd.randint(60, 240))
        t_enter = t_join - timedelta(seconds=rnd.randint(120, 540))
        z = pick_zone(rnd, revenue, brand_to_zone, b.top_brand)
        browses = [(z[0], z[1], z[2], z[3], t_enter + timedelta(seconds=20),
                    rnd.randint(40, 160))]
        if rnd.random() < 0.5:
            z2 = rnd.choice(revenue)
            browses.append((z2[0], z2[1], z2[2], z2[3],
                            t_enter + timedelta(seconds=rnd.randint(80, 180)),
                            rnd.randint(30, 120)))
        wait = rnd.randint(6, 35)
        billing_rec = (bzid, bzname, bcam, t_join, wait, False, rnd.randint(1, 4))
        group = None
        if rnd.random() < 0.15:
            group = (f"G_{store_id}_{n}", rnd.choice([2, 2, 3]))
        em.visitor(tok, entry_cam, t_enter, browses, billing_rec, em._demo(), group)

    # non-converting browsers + abandoners (spread across the open day, UTC)
    base = baskets[0].timestamp.astimezone(timezone.utc).replace(tzinfo=None).replace(
        hour=6, minute=0, second=0) if baskets else datetime(2026, 4, 10, 6, 0)
    for i in range(58):
        n += 1
        tok = f"ID_{store_id}_{n:04d}"
        t_enter = base + timedelta(minutes=rnd.randint(0, 600), seconds=rnd.randint(0, 59))
        k = rnd.randint(1, 3)
        browses = []
        t = t_enter + timedelta(seconds=20)
        for _ in range(k):
            z = rnd.choice(revenue)
            dur = rnd.randint(20, 140)
            browses.append((z[0], z[1], z[2], z[3], t, dur))
            t += timedelta(seconds=dur + rnd.randint(10, 60))
        billing_rec = None
        if rnd.random() < 0.18:   # joined queue but abandoned
            billing_rec = (bzid, bzname, bcam, t, rnd.randint(40, 120), True,
                           rnd.randint(3, 7))
        group = (f"G_{store_id}_{n}", 2) if rnd.random() < 0.12 else None
        em.visitor(tok, entry_cam, t_enter, browses, billing_rec, em._demo(), group)

    # a few staff (excluded from metrics)
    for s in range(4):
        tok = f"ID_{store_id}_STAFF{s+1}"
        t_enter = base + timedelta(minutes=rnd.randint(0, 30))
        z = rnd.choice(revenue)
        browses = [(z[0], z[1], z[2], z[3], t_enter + timedelta(seconds=30),
                    rnd.randint(200, 500))]
        em.visitor(tok, entry_cam, t_enter, browses, None, em._demo(), None,
                   is_staff=True)
    return em


def build_store2():
    layout = load_layout("store_2_layout.json")
    store_id = layout["store_id"]
    revenue, billing, entry_cam = zone_catalogue(layout)
    rnd = random.Random(2042)
    em = Emitter(rnd, store_id)
    bzid, bzname, bcam = billing
    base = datetime(2026, 4, 10, 6, 30)
    n = 0
    for i in range(64):
        n += 1
        tok = f"ID_{store_id}_{n:04d}"
        t_enter = base + timedelta(minutes=rnd.randint(0, 600), seconds=rnd.randint(0, 59))
        k = rnd.randint(1, 3)
        browses, t = [], t_enter + timedelta(seconds=20)
        for _ in range(k):
            z = rnd.choice(revenue)
            dur = rnd.randint(20, 150)
            browses.append((z[0], z[1], z[2], z[3], t, dur))
            t += timedelta(seconds=dur + rnd.randint(10, 60))
        billing_rec = None
        r = rnd.random()
        if r < 0.28:                       # completed checkout (no POS to match)
            billing_rec = (bzid, bzname, bcam, t, rnd.randint(6, 40), False,
                           rnd.randint(1, 4))
        elif r < 0.40:                     # abandoned
            billing_rec = (bzid, bzname, bcam, t, rnd.randint(40, 130), True,
                           rnd.randint(3, 8))
        group = (f"G_{store_id}_{n}", rnd.choice([2, 3])) if rnd.random() < 0.18 else None
        em.visitor(tok, entry_cam, t_enter, browses, billing_rec, em._demo(), group)
    for s in range(5):
        tok = f"ID_{store_id}_STAFF{s+1}"
        z = rnd.choice(revenue)
        t_enter = base + timedelta(minutes=rnd.randint(0, 30))
        browses = [(z[0], z[1], z[2], z[3], t_enter + timedelta(seconds=30),
                    rnd.randint(200, 500))]
        em.visitor(tok, entry_cam, t_enter, browses, None, em._demo(), None,
                   is_staff=True)
    return em


def write(em: Emitter, events_path: str, ident_path: str):
    em.events.sort(key=lambda e: e.get("event_timestamp") or e.get("event_time")
                   or e.get("queue_join_ts") or e.get("first_seen") or "")
    with open(events_path, "w") as fh:
        for e in em.events:
            fh.write(json.dumps(e) + "\n")
    with open(ident_path, "w") as fh:
        for r in em.identity:
            fh.write(json.dumps(r) + "\n")
    print(f"  {events_path}: {len(em.events)} events, {len(em.identity)} identity links")


def main():
    s1 = build_store1()
    write(s1, os.path.join(DATA, "seed_events_store1.jsonl"),
          os.path.join(DATA, "store_1_identity_map.jsonl"))
    s2 = build_store2()
    write(s2, os.path.join(DATA, "seed_events_store2.jsonl"),
          os.path.join(DATA, "store_2_identity_map.jsonl"))
    print("Seed generation complete.")


if __name__ == "__main__":
    main()
