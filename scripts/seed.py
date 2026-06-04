#!/usr/bin/env python3
"""Seed the datastore: load POS baskets + an event stream.

POS is reference data (no public ingest endpoint), so it is upserted straight
into pos_transactions. Events are loaded either:
  * directly into the DB (default, fast — used by tests and quick local starts), or
  * through the live POST /events/ingest API (--api URL) so we exercise the real
    ingest/validation/idempotency path end to end.

Idempotent: safe to run repeatedly (e.g. on every `docker compose up`).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


async def _upsert_pos(baskets):
    from sqlalchemy import select
    from app.db import get_sessionmaker, init_models, wait_for_db
    from app.models import PosTransaction
    await wait_for_db()
    await init_models()
    sm = get_sessionmaker()
    async with sm() as s:
        existing = set((await s.execute(select(PosTransaction.transaction_id))).scalars().all())
        added = 0
        for b in baskets:
            if b.transaction_id in existing:
                continue
            s.add(PosTransaction(
                transaction_id=b.transaction_id, store_id=b.store_id,
                timestamp=b.timestamp.astimezone(timezone.utc).replace(tzinfo=None),
                basket_value_inr=b.basket_value_inr, num_items=b.num_items,
                top_brand=b.top_brand, brands=b.brands,
                salesperson=b.salesperson,
                raw={"brands": b.brands, "top_brand": b.top_brand},
            ))
            added += 1
        await s.commit()
        return added, len(baskets)


async def _load_events_db(events):
    from app.db import get_sessionmaker
    from app.ingestion import ingest_events
    sm = get_sessionmaker()
    total = {"accepted": 0, "duplicates": 0, "rejected": 0}
    async with sm() as s:
        for i in range(0, len(events), 500):
            r = await ingest_events(s, events[i:i + 500])
            for k in total:
                total[k] += r[k]
    return total


def _load_events_api(events, api_url):
    import time
    import urllib.request
    total = {"accepted": 0, "duplicates": 0, "rejected": 0}
    url = api_url.rstrip("/") + "/events/ingest"
    for i in range(0, len(events), 500):
        batch = events[i:i + 500]
        data = json.dumps({"events": batch}).encode()
        req = urllib.request.Request(url, data=data,
                                     headers={"Content-Type": "application/json"})
        for attempt in range(10):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    r = json.loads(resp.read())
                for k in total:
                    total[k] += r.get(k, 0)
                break
            except Exception as exc:  # API may still be booting
                if attempt == 9:
                    raise
                print(f"  ingest retry {attempt+1}: {exc}", file=sys.stderr)
                time.sleep(2)
    return total


# (store_id, seed_events_filename, has_pos) — POS exists only for Store 1.
_STORES = [
    ("ST1008", "seed_events_store1.jsonl", True),
    ("ST2042", "seed_events_store2.jsonl", False),
]


async def main_async(args):
    from app.pos_loader import parse_pos_csv

    # POS first (reference data) — only Store 1 has a real export.
    baskets = parse_pos_csv(args.pos)
    added, total = await _upsert_pos(baskets)
    print(f"POS: {added} new baskets loaded ({total} total in file)")

    grand = {"accepted": 0, "duplicates": 0, "rejected": 0, "n": 0}
    stores = _STORES if not args.events else [(None, args.events, False)]
    for store_id, fname, _has_pos in stores:
        path = fname if os.path.isabs(fname) else os.path.join(HERE, "data", fname)
        if not os.path.exists(path):
            print(f"  (skip {fname}: not found)")
            continue
        with open(path) as fh:
            events = [json.loads(l) for l in fh if l.strip()]
        res = (_load_events_api(events, args.api) if args.api
               else await _load_events_db(events))
        label = store_id or os.path.basename(path)
        print(f"Events [{label}]: {res['accepted']} accepted, {res['duplicates']} "
              f"duplicates, {res['rejected']} rejected (of {len(events)})")
        for k in ("accepted", "duplicates", "rejected"):
            grand[k] += res[k]
        grand["n"] += len(events)
    print(f"Events TOTAL: {grand['accepted']} accepted, {grand['duplicates']} "
          f"duplicates, {grand['rejected']} rejected (of {grand['n']})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pos", default=os.path.join(HERE, "data", "pos_transactions.csv"))
    ap.add_argument("--events", default=None,
                    help="Ingest a single events file instead of the per-store seed set.")
    ap.add_argument("--api", default=os.environ.get("API_URL"),
                    help="If set, POST events to this API base URL instead of direct DB insert.")
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
