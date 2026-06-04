# PROMPT: "Tests for /metrics under the new schema: staff excluded from visitors,
#   empty store returns zeros, dwell is the zone_entered->zone_exited delta,
#   conversion never exceeds baskets, and demographics/groups are computed from
#   entry events."
# CHANGES MADE: unique_visitors now keys on id_token (entry/exit); staff carry
#   is_staff on the entry event. Dwell asserts the real time delta (not a dwell_ms
#   field, which no longer exists). Conversion uses a billing QUEUE interval, so
#   the test posts a queue_completed + a matching basket within the window.
from __future__ import annotations

from datetime import timedelta

import pytest

from tests.conftest import (BASE, entry, insert_basket, post_events, queue,
                            zone)

pytestmark = pytest.mark.asyncio


async def test_empty_store_returns_zeros(client):
    m = (await client.get("/stores/ST1008/metrics")).json()
    assert m["unique_visitors"] == 0
    assert m["conversion_rate"] == 0.0
    assert m["data_confidence"] is False


async def test_staff_excluded_from_visitors(client):
    await post_events(client, [
        entry("CUST1"),
        entry("STAFF1", is_staff=True),
    ])
    m = (await client.get("/stores/ST1008/metrics")).json()
    assert m["unique_visitors"] == 1


async def test_dwell_is_enter_exit_delta(client):
    await post_events(client, [
        entry("V1"),
        zone(7, "S1_MAKEUP_1", entered=True, offset_s=0),
        zone(7, "S1_MAKEUP_1", entered=False, offset_s=45),   # 45s dwell
    ])
    m = (await client.get("/stores/ST1008/metrics")).json()
    zones = {z["zone_id"]: z for z in m["avg_dwell_per_zone"]}
    assert zones["S1_MAKEUP_1"]["avg_dwell_s"] == 45.0
    assert zones["S1_MAKEUP_1"]["visits"] == 1


async def test_conversion_bounded_by_baskets(client, app_module):
    # two billing tracks, but only ONE basket -> at most one conversion
    await post_events(client, [
        entry("A"), entry("B"),
        queue(11, join_offset_s=0, wait=20),
        queue(12, join_offset_s=10, wait=20),
    ])
    await insert_basket(app_module, "T1", BASE + timedelta(seconds=40), 500.0)
    m = (await client.get("/stores/ST1008/metrics")).json()
    assert m["total_baskets"] == 1
    assert m["converted_visitors"] <= 1


async def test_demographics_and_groups(client):
    await post_events(client, [
        entry("A", gender="F", age=29, age_bucket="25-34", group_id="G1", group_size=2),
        entry("B", gender="F", age=30, age_bucket="25-34", group_id="G1", group_size=2),
        entry("C", gender="M", age=41, age_bucket="35-44", face_hidden=True),
    ])
    m = (await client.get("/stores/ST1008/metrics")).json()
    demo = m["demographics"]
    assert demo["gender_distribution"] == {"F": 2, "M": 1}
    assert demo["sample_size"] == 3
    assert round(demo["face_hidden_pct"], 4) == round(1 / 3, 4)
    groups = m["groups"]
    assert groups["num_groups"] == 1
    assert round(groups["grouped_visitor_share"], 4) == round(2 / 3, 4)
