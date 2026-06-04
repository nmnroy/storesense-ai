"""Shared pytest fixtures + per-family event factories for the prescribed schema.

Each test runs against a FRESH temp SQLite DB so cases are fully isolated. The
`client` fixture drives the real ASGI app (lifespan included), so tests exercise
the same code path reviewers hit over HTTP.

The new schema has three event families plus an identity link; the factories
`entry`, `zone`, `queue` and `identity` build schema-valid dicts for each.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest_asyncio


@pytest_asyncio.fixture
async def app_module(tmp_path, monkeypatch):
    """Point the app at a throwaway SQLite file and reset cached singletons."""
    db_file = tmp_path / f"test_{uuid.uuid4().hex}.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("TODAY_ANCHOR", "latest_event")

    from app.config import get_settings
    get_settings.cache_clear()

    import app.db as db
    await db.dispose()

    from app import main
    from app.db import init_models, wait_for_db
    await wait_for_db()
    await init_models()
    yield main
    await db.dispose()


@pytest_asyncio.fixture
async def client(app_module):
    from httpx import ASGITransport, AsyncClient
    app = app_module.app
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://test") as c:
            yield c


# ── Event factories ───────────────────────────────────────────────────────────
BASE = datetime(2026, 4, 10, 14, 0, 0, tzinfo=timezone.utc)
ENTRY_CAM = "S1_CAM3_ENTRY"
ZONE_CAM = "S1_CAM1_ZONE"
BILL_CAM = "S1_CAM5_BILLING"


def _ts(offset_s, ts=None):
    return (ts or (BASE + timedelta(seconds=offset_s))).isoformat()


def entry(id_token, *, kind="entry", offset_s=0, store="ST1008", camera=ENTRY_CAM,
          is_staff=False, gender="F", age=28, age_bucket="25-34",
          face_hidden=False, group_id=None, group_size=None, ts=None):
    return {
        "event_type": kind, "id_token": id_token, "store_code": store.lower().replace("st", "store_"),
        "camera_id": camera, "event_timestamp": _ts(offset_s, ts), "is_staff": is_staff,
        "gender_pred": gender, "age_pred": age, "age_bucket": age_bucket,
        "is_face_hidden": face_hidden, "group_id": group_id, "group_size": group_size,
    }


def zone(track_id, zone_id, *, entered=True, offset_s=0, store="ST1008",
         camera=ZONE_CAM, zone_type="SHELF", revenue=True, zone_name=None,
         gender="F", age=28, age_bucket="25-34", ts=None):
    return {
        "event_type": "zone_entered" if entered else "zone_exited",
        "track_id": track_id, "store_id": store, "camera_id": camera,
        "zone_id": zone_id, "zone_name": zone_name or zone_id, "zone_type": zone_type,
        "is_revenue_zone": "Yes" if revenue else "No", "event_time": _ts(offset_s, ts),
        "zone_hotspot_x": 0.5, "zone_hotspot_y": 0.5,
        "gender": gender, "age": age, "age_bucket": age_bucket,
    }


def queue(track_id, *, store="ST1008", camera=BILL_CAM, zone_id="S1_BILLING",
          join_offset_s=0, wait=10, position=1, abandoned=False, qid=None,
          gender="F", age=28, age_bucket="25-34"):
    join = BASE + timedelta(seconds=join_offset_s)
    served = None if abandoned else join + timedelta(seconds=wait)
    exit_ts = join + timedelta(seconds=wait + 20)
    return {
        "queue_event_id": qid or str(uuid.uuid4()),
        "event_type": "queue_abandoned" if abandoned else "queue_completed",
        "track_id": track_id, "store_id": store, "camera_id": camera,
        "zone_id": zone_id, "zone_name": "Billing", "zone_type": "BILLING",
        "is_revenue_zone": "Yes", "queue_join_ts": join.isoformat(),
        "queue_served_ts": served.isoformat() if served else None,
        "queue_exit_ts": exit_ts.isoformat(), "wait_seconds": wait,
        "queue_position_at_join": position, "abandoned": abandoned,
        "zone_hotspot_x": 0.5, "zone_hotspot_y": 0.5,
        "gender": gender, "age": age, "age_bucket": age_bucket,
    }


def identity(track_id, id_token, *, store="ST1008", camera=ZONE_CAM, offset_s=0):
    return {
        "event_type": "identity_link", "store_id": store, "camera_id": camera,
        "track_id": track_id, "id_token": id_token,
        "first_seen": _ts(offset_s), "last_seen": _ts(offset_s + 60),
    }


async def post_events(client, events):
    return await client.post("/events/ingest", json={"events": events})


async def insert_basket(app_module, transaction_id, ts, value, store_id="ST1008",
                        top_brand="Faces Canada"):
    """Insert a POS basket directly (no public POS endpoint)."""
    from app.db import get_sessionmaker
    from app.models import PosTransaction
    sm = get_sessionmaker()
    async with sm() as s:
        s.add(PosTransaction(
            transaction_id=transaction_id, store_id=store_id,
            timestamp=ts.astimezone(timezone.utc).replace(tzinfo=None),
            basket_value_inr=value, num_items=1, top_brand=top_brand,
            brands=[top_brand], salesperson="kasthuri v", raw={}))
        await s.commit()
