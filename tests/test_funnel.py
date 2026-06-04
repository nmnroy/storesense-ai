# PROMPT: "Tests proving the funnel stays monotonically non-increasing even though
#   stages are measured in different identity units (entry id_tokens vs per-camera
#   tracks), an all-staff clip yields an all-zero funnel, and re-entry (entry then
#   a second entry, same id_token) is counted once."
# CHANGES MADE: Added an explicit case where the raw zone-visit track count exceeds
#   the entry count, to pin the min() clamp that guarantees monotonicity.
from __future__ import annotations

import pytest

from tests.conftest import entry, post_events, zone

pytestmark = pytest.mark.asyncio


def _stage(stages, name):
    return next(s for s in stages if s["stage"] == name)["sessions"]


async def test_funnel_monotonic_with_clamp(client):
    # ONE visitor, but TWO zone tracks (track ids differ) — raw Zone Visit would be
    # 2 > Entry 1. The clamp must hold Zone Visit <= Entry.
    await post_events(client, [
        entry("V1"),
        zone(1, "S1_FAC", offset_s=0), zone(1, "S1_FAC", entered=False, offset_s=30),
        zone(2, "S1_MAKEUP_1", offset_s=0), zone(2, "S1_MAKEUP_1", entered=False, offset_s=30),
    ])
    f = (await client.get("/stores/ST1008/funnel")).json()
    sessions = [s["sessions"] for s in f["stages"]]
    assert sessions == sorted(sessions, reverse=True)   # non-increasing
    assert _stage(f["stages"], "Zone Visit") <= _stage(f["stages"], "Entry")


async def test_reentry_counted_once(client):
    await post_events(client, [
        entry("V1", offset_s=0),
        entry("V1", kind="exit", offset_s=60),
        entry("V1", offset_s=120),   # same id_token re-enters
    ])
    f = (await client.get("/stores/ST1008/funnel")).json()
    assert _stage(f["stages"], "Entry") == 1


async def test_all_staff_zero_funnel(client):
    await post_events(client, [entry("S1", is_staff=True), entry("S2", is_staff=True)])
    f = (await client.get("/stores/ST1008/funnel")).json()
    assert all(s["sessions"] == 0 for s in f["stages"])
