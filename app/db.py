"""Async SQLAlchemy engine/session management with production-shaped startup.

Portability matters here: the exact same code path runs against PostgreSQL
(docker-compose) and SQLite (tests / zero-infra local run). The only dialect-aware
spot is the idempotent upsert in ingestion.py, which branches on engine name.

`wait_for_db` retries the connection on boot so `docker compose up` does not race
the Postgres container. `ping` backs the /health endpoint and the graceful-503
behaviour (a DB outage surfaces as 503, never a raw stack trace).
"""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings

log = logging.getLogger("store-intelligence.db")


class Base(DeclarativeBase):
    pass


_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def _make_engine() -> AsyncEngine:
    settings = get_settings()
    url = settings.database_url
    kwargs: dict = {"echo": False, "future": True}
    if url.startswith("postgresql"):
        kwargs.update(pool_size=settings.db_pool_size,
                      max_overflow=settings.db_max_overflow,
                      pool_pre_ping=True)
    return create_async_engine(url, **kwargs)


def get_engine() -> AsyncEngine:
    global _engine, _sessionmaker
    if _engine is None:
        _engine = _make_engine()
        _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False,
                                           class_=AsyncSession)
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    if _sessionmaker is None:
        get_engine()
    assert _sessionmaker is not None
    return _sessionmaker


async def get_session() -> AsyncSession:  # FastAPI dependency
    sm = get_sessionmaker()
    async with sm() as session:
        yield session


def dialect_name() -> str:
    return get_engine().dialect.name


async def wait_for_db() -> None:
    """Retry the first connection so we don't crash-loop ahead of Postgres."""
    settings = get_settings()
    engine = get_engine()
    last_err: Exception | None = None
    for attempt in range(1, settings.db_connect_retries + 1):
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            log.info("database reachable", extra={"attempt": attempt})
            return
        except Exception as exc:  # pragma: no cover - timing dependent
            last_err = exc
            log.warning("database not ready, retrying",
                        extra={"attempt": attempt, "error": str(exc)})
            await asyncio.sleep(settings.db_connect_retry_delay_s)
    raise RuntimeError(f"database unreachable after retries: {last_err}")


async def init_models() -> None:
    """Create tables if absent (idempotent). Real prod would use Alembic; the
    schema here is small and append-only so create_all is an honest choice — see
    CHOICES.md."""
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def ping() -> bool:
    """True if the DB answers. Used by /health and graceful degradation."""
    try:
        engine = get_engine()
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def dispose() -> None:
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _sessionmaker = None
