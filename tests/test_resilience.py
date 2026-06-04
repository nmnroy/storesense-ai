# PROMPT: "Write a test that simulates the database being unavailable and asserts
#   the API returns HTTP 503 with a structured JSON body (error code + trace_id)
#   and NO raw stack trace, for the graceful-degradation requirement."
# CHANGES MADE: The model patched the engine; cleaner to override the FastAPI
#   get_session dependency to raise OperationalError, which exercises the real
#   exception handler path. Added an assertion that the body contains no
#   'Traceback' string.
from __future__ import annotations

import pytest
from sqlalchemy.exc import OperationalError

from tests.conftest import entry

pytestmark = pytest.mark.asyncio


async def test_db_down_returns_structured_503(app_module, client):
    from app.db import get_session
    app = app_module.app

    async def _boom():
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))
        yield  # pragma: no cover

    app.dependency_overrides[get_session] = _boom
    try:
        r = await client.get("/stores/ST1008/metrics")
        assert r.status_code == 503
        body = r.json()
        assert body["error"] == "database_unavailable"
        assert "trace_id" in body and body["trace_id"]
        assert "Traceback" not in r.text and "connection refused" not in r.text
    finally:
        app.dependency_overrides.pop(get_session, None)


async def test_trace_id_is_returned_and_honoured(client):
    # caller-supplied trace id should be echoed through the structured logs path
    r = await client.post("/events/ingest", headers={"X-Trace-Id": "trace-abc"},
                          json={"events": [entry("V1")]})
    assert r.status_code == 200
    assert r.json()["trace_id"] == "trace-abc"
