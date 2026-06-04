# PROMPT: "Test the new queue analytics: avg/p90 wait, abandonment rate from
#   queue_completed vs queue_abandoned, avg queue position, and that the /queue
#   endpoint returns them."
# CHANGES MADE: Built the stats from explicit queue events (the new schema carries
#   wait_seconds/queue_position_at_join/abandoned directly) rather than inferring
#   from billing presence as the old pipeline did.
from __future__ import annotations

import pytest

from tests.conftest import post_events, queue

pytestmark = pytest.mark.asyncio


async def test_queue_stats(client):
    await post_events(client, [
        queue(1, wait=10, position=1, abandoned=False),
        queue(2, wait=20, position=2, abandoned=False),
        queue(3, wait=120, position=5, abandoned=True),
    ])
    q = (await client.get("/stores/ST1008/queue")).json()["queue"]
    assert q["completed"] == 2 and q["abandoned"] == 1
    assert q["total_queue_events"] == 3
    assert round(q["abandonment_rate"], 4) == round(1 / 3, 4)
    assert q["avg_wait_s"] == 50.0          # (10+20+120)/3
    assert q["p90_wait_s"] == 120.0


async def test_queue_endpoint_alias(client):
    await post_events(client, [queue(1, wait=10)])
    r = await client.get("/queue")
    assert r.status_code == 200
    assert r.json()["queue"]["completed"] == 1
