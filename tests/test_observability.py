# PROMPT: "Test the dashboard's new read-only data sources: /events/recent returns
#   the real ingested events newest-first, /cameras reports per-camera event counts
#   from the layout with fps telemetry disabled (null, not faked), and /metrics now
#   exposes staff-exclusion + re-entry analytics derived from real events."
# CHANGES MADE: Asserted fps is None and fps_telemetry_enabled is False (the
#   integrity-safe 'telemetry not enabled' contract), and that staff exclusion is
#   computed from staff vs customer entry events, not hardcoded.
from __future__ import annotations

import pytest

from tests.conftest import entry, post_events, queue, zone

pytestmark = pytest.mark.asyncio


async def test_recent_events_are_real_and_newest_first(client):
    await post_events(client, [
        entry("V1", offset_s=0),
        zone(5, "S1_FAC", offset_s=20),
        queue(7, join_offset_s=40, abandoned=True),
    ])
    r = (await client.get("/stores/ST1008/events/recent?limit=10")).json()
    assert len(r["events"]) == 3
    ts = [e["ts"] for e in r["events"]]
    assert ts == sorted(ts, reverse=True)                 # newest first
    labels = " ".join(e["label"] for e in r["events"])
    assert "ENTRY" in labels and "QUEUE_ABANDON" in labels


async def test_recent_events_empty_when_none(client):
    r = (await client.get("/stores/ST2042/events/recent")).json()
    assert r["events"] == []                              # honest empty, no fake events


async def test_cameras_real_counts_fps_unavailable(client):
    await post_events(client, [zone(1, "S1_MAKEUP_1", camera="S1_CAM2_ZONE")])
    r = (await client.get("/stores/ST1008/cameras")).json()
    assert r["fps_telemetry_enabled"] is False
    cams = {c["camera_id"]: c for c in r["cameras"]}
    assert "S1_CAM2_ZONE" in cams
    assert cams["S1_CAM2_ZONE"]["fps"] is None            # never fabricated
    assert cams["S1_CAM2_ZONE"]["event_count"] >= 1 and cams["S1_CAM2_ZONE"]["status"] == "ONLINE"
    # a declared-but-unused camera reports NO_DATA, not a guess
    assert cams["S1_CAM5_BILLING"]["status"] == "NO_DATA"


async def test_metrics_staff_and_reentry(client):
    await post_events(client, [
        entry("C1"), entry("C2"),
        entry("S1", is_staff=True),
        entry("C1", offset_s=120),                        # C1 re-enters
    ])
    m = (await client.get("/stores/ST1008/metrics")).json()
    assert m["staff_filter"]["customer_events"] == 3      # C1, C2, C1-again
    assert m["staff_filter"]["staff_events"] == 1
    assert m["staff_filter"]["staff_exclusion_rate"] == round(1/4, 4)
    assert m["reentry"]["returning_visitors"] == 1        # C1
    assert m["reentry"]["re_entries"] == 1
