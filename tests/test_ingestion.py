# PROMPT: "Test the prescribed-schema ingest: each event family validates and
#   persists, ingest is idempotent per family key, a malformed event is reported
#   without failing the batch, and store_code is canonicalised to store_id."
# CHANGES MADE: Replaced the old single-family ENTRY/EXIT tests with one case per
#   family (entry/exit, zone, queue, identity_link) and pinned the cross-family
#   idempotency keys (entry/exit + zone have no event_id, so the API derives a
#   deterministic uid; re-posting the same record must be a duplicate no-op).
from __future__ import annotations

import pytest

from tests.conftest import entry, identity, post_events, queue, zone

pytestmark = pytest.mark.asyncio


async def test_each_family_accepts(client):
    evs = [
        entry("V1"),
        entry("V1", kind="exit", offset_s=120),
        zone(101, "S1_MAKEUP_1", offset_s=10),
        zone(101, "S1_MAKEUP_1", entered=False, offset_s=70),
        queue(102, join_offset_s=80),
        identity(101, "V1"),
    ]
    r = await post_events(client, evs)
    assert r.status_code == 200
    body = r.json()
    assert body["accepted"] == 6 and body["rejected"] == 0


async def test_idempotent_replay(client):
    evs = [entry("V1"), zone(5, "S1_FAC", offset_s=5), queue(9, qid="Q-FIXED")]
    first = (await post_events(client, evs)).json()
    assert first["accepted"] == 3
    second = (await post_events(client, evs)).json()
    assert second["accepted"] == 0 and second["duplicates"] == 3


async def test_partial_success_on_malformed(client):
    bad = {"event_type": "zone_entered"}  # missing track_id/store_id/zone_id/ts
    r = await post_events(client, [entry("OK"), bad])
    body = r.json()
    assert body["accepted"] == 1 and body["rejected"] == 1
    assert body["errors"][0]["index"] == 1


async def test_store_code_canonicalised(client):
    # entry arrives with store_code "store_1008"; must persist as ST1008.
    await post_events(client, [entry("V1", store="ST1008")])
    from app.db import get_sessionmaker
    from app.models import Event
    from sqlalchemy import select
    sm = get_sessionmaker()
    async with sm() as s:
        rows = (await s.execute(select(Event.store_id))).scalars().all()
    assert set(rows) == {"ST1008"}


async def test_unknown_event_type_rejected(client):
    r = await post_events(client, [{"event_type": "teleport", "store_id": "ST1008"}])
    assert r.json()["rejected"] == 1
