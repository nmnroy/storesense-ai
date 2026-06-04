# PROMPT: "Prove the bare /metrics, /funnel, /heatmap, /anomalies, /demographics
#   and /queue alias routes resolve to the default store and return what the
#   canonical /stores/{id}/... paths return; cover the ?store_id= override and a
#   second store."
# CHANGES MADE: Strips the volatile generated_at before comparing; asserts the
#   alias reports the configured default store_id (ST1008), not a hardcoded literal.
from __future__ import annotations

import pytest

from tests.conftest import entry, post_events

pytestmark = pytest.mark.asyncio

ALIASES = ["metrics", "funnel", "heatmap", "anomalies", "demographics", "queue"]


def _stable(body: dict) -> dict:
    return {k: v for k, v in body.items() if k != "generated_at"}


@pytest.mark.parametrize("name", ALIASES)
async def test_alias_matches_canonical(client, name):
    await post_events(client, [entry("V1")])
    alias = await client.get(f"/{name}")
    canon = await client.get(f"/stores/ST1008/{name}")
    assert alias.status_code == 200 and canon.status_code == 200
    assert _stable(alias.json()) == _stable(canon.json())


async def test_alias_resolves_default_store(client):
    assert (await client.get("/metrics")).json()["store_id"] == "ST1008"


async def test_store_id_override_second_store(client):
    await post_events(client, [entry("V1", store="ST2042")])
    body = (await client.get("/metrics?store_id=ST2042")).json()
    assert body["store_id"] == "ST2042"
    assert body["unique_visitors"] == 1
