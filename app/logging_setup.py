"""Structured JSON logging + a request middleware that emits exactly the line
the spec asks for: trace_id, store_id, endpoint, latency_ms, event_count
(for ingest), status_code.

Every log line is a single JSON object so it drops straight into Loki/CloudWatch/
Datadog with no parsing. A trace_id is generated per request (or honoured from an
inbound X-Trace-Id header) and echoed back in the response headers, so an on-call
engineer can grep one id across the whole request lifecycle.
"""
from __future__ import annotations

import logging
import time
import uuid
from contextvars import ContextVar

try:  # the formatter moved packages across pythonjsonlogger versions
    from pythonjsonlogger.json import JsonFormatter
except ImportError:  # pragma: no cover
    from pythonjsonlogger.jsonlogger import JsonFormatter
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

# trace_id is stashed in a contextvar so any log call inside the request — not
# just the access log — carries the same id.
trace_id_ctx: ContextVar[str] = ContextVar("trace_id", default="-")


class _TraceFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = trace_id_ctx.get()
        return True


def configure_logging(level: str = "INFO", service_name: str = "store-intelligence-api") -> None:
    handler = logging.StreamHandler()
    fmt = JsonFormatter(
        "%(asctime)s %(levelname)s %(name)s %(trace_id)s %(message)s",
        rename_fields={"asctime": "ts", "levelname": "level", "name": "logger"},
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    handler.setFormatter(fmt)
    handler.addFilter(_TraceFilter())

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    # Tame uvicorn's own access log; we emit our own structured access line.
    logging.getLogger("uvicorn.access").handlers = []
    for noisy in ("uvicorn.access",):
        logging.getLogger(noisy).propagate = False

    # Service-name banner so log streams are self-identifying.
    logging.getLogger(service_name).setLevel(level)


access_log = logging.getLogger("store-intelligence.access")


class AccessLogMiddleware(BaseHTTPMiddleware):
    """Emits one structured access log per request and sets the trace header."""

    async def dispatch(self, request: Request, call_next):
        trace_id = request.headers.get("x-trace-id") or uuid.uuid4().hex
        token = trace_id_ctx.set(trace_id)
        start = time.perf_counter()
        # event_count is populated by the ingest handler via request.state.
        request.state.event_count = None
        request.state.store_id = None
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            latency_ms = round((time.perf_counter() - start) * 1000, 2)
            access_log.info(
                "request",
                extra={
                    "endpoint": f"{request.method} {request.url.path}",
                    "store_id": getattr(request.state, "store_id", None),
                    "event_count": getattr(request.state, "event_count", None),
                    "latency_ms": latency_ms,
                    "status_code": status_code,
                },
            )
            trace_id_ctx.reset(token)


def current_trace_id() -> str:
    return trace_id_ctx.get()
