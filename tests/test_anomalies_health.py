# PROMPT: "Tests for /anomalies (dead zone when a revenue zone has no recent
#   visits, conversion-drop INFO when history is short) and /health (db up,
#   per-store last_event_at + lag, status field) under the new schema."
# CHANGES MADE: Dead-zone now queries zone_entered events; the visited zone must
#   NOT be flagged while every other revenue zone is. Time anchors to the latest
#   event so the dead-zone window is deterministic.
from __future__ import annotations

import pytest

from tests.conftest import entry, post_events, zone

pytestmark = pytest.mark.asyncio


async def test_dead_zone_flags_unvisited_revenue_zone(client):
    await post_events(client, [
        entry("V1"),
        zone(3, "S1_MAKEUP_1", offset_s=0),
        zone(3, "S1_MAKEUP_1", entered=False, offset_s=30),
    ])
    a = (await client.get("/stores/ST1008/anomalies")).json()
    dead = {x["zone_id"] for x in a["anomalies"] if x["type"] == "DEAD_ZONE"}
    assert "S1_MAKEUP_1" not in dead          # visited -> alive
    assert "S1_FAC" in dead                    # never visited -> dead


async def test_conversion_drop_info_when_short_history(client):
    await post_events(client, [entry("V1")])
    a = (await client.get("/stores/ST1008/anomalies")).json()
    cd = [x for x in a["anomalies"] if x["type"] == "CONVERSION_DROP"]
    assert cd and cd[0]["severity"] == "INFO"


async def test_health_reports_store(client):
    await post_events(client, [entry("V1")])
    h = (await client.get("/health")).json()
    assert h["database"] == "up"
    ids = {s["store_id"] for s in h["stores"]}
    assert "ST1008" in ids
