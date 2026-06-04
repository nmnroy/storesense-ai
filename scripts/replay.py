#!/usr/bin/env python3
"""Replay an event stream into the live API in time order, optionally paced to
simulate real time so the dashboard visibly updates.

  python scripts/replay.py --api http://localhost:8000 --speed 120
    -> 1 real second of store time per (1/120)s, i.e. the ~11h day in ~5 min.
  python scripts/replay.py --api ... --speed 0     -> as fast as possible.

POS baskets are loaded once up front (direct DB) so conversion correlates.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import urllib.request
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _post(api, events):
    data = json.dumps({"events": events}).encode()
    req = urllib.request.Request(api.rstrip("/") + "/events/ingest", data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


async def _seed_pos(pos_path):
    from scripts.seed import _upsert_pos
    from app.pos_loader import parse_pos_csv
    added, total = await _upsert_pos(parse_pos_csv(pos_path))
    print(f"POS: {added} baskets loaded ({total} total)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--events", default=os.path.join(HERE, "data", "seed_events_store1.jsonl"))
    ap.add_argument("--pos", default=os.path.join(HERE, "data", "pos_transactions.csv"))
    ap.add_argument("--speed", type=float, default=120.0,
                    help="store-seconds per wall-second; 0 = no pacing")
    ap.add_argument("--no-pos", action="store_true")
    args = ap.parse_args()

    if not args.no_pos:
        asyncio.run(_seed_pos(args.pos))

    def _et(e):
        # each family carries its time under a different key
        s = (e.get("event_timestamp") or e.get("event_time")
             or e.get("queue_join_ts") or e.get("first_seen"))
        return datetime.fromisoformat(s).timestamp()

    events = [json.loads(l) for l in open(args.events) if l.strip()]
    events.sort(key=_et)
    print(f"replaying {len(events)} events at speed x{args.speed} -> {args.api}")

    t0_stream = _et(events[0])
    t0_wall = time.time()
    buf, last_ts = [], t0_stream
    sent = 0
    for e in events:
        ts = _et(e)
        if args.speed > 0:
            target_wall = t0_wall + (ts - t0_stream) / args.speed
            delay = target_wall - time.time()
            if delay > 0.02 and buf:
                _post(args.api, buf); sent += len(buf); buf = []
            if delay > 0:
                time.sleep(min(delay, 1.0))
        buf.append(e)
        if len(buf) >= 100:
            _post(args.api, buf); sent += len(buf); buf = []
    if buf:
        _post(args.api, buf); sent += len(buf)
    print(f"done: replayed {sent} events")


if __name__ == "__main__":
    main()
