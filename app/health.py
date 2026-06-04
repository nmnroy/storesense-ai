"""GET /health — what an on-call engineer checks first.

Reports DB reachability and, per store, the lag since the last ingested event
with a STALE_FEED flag when it exceeds the configured threshold. Returns HTTP 200
with status 'degraded' (not a 5xx) when the feed is stale but the service is up,
and is used by graceful-degradation logic when the DB is down.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import ping
from app.models import Event, HealthResponse, StoreHealth


async def compute_health(session: AsyncSession) -> HealthResponse:
    settings = get_settings()
    db_up = await ping()
    now = datetime.now(timezone.utc)
    stores: list[StoreHealth] = []
    any_stale = False

    if db_up:
        rows = await session.execute(
            select(Event.store_id, func.max(Event.event_ts)).group_by(Event.store_id)
        )
        for store_id, last_ts in rows.all():
            if last_ts is None:
                stores.append(StoreHealth(store_id=store_id, last_event_at=None,
                                          lag_seconds=None, stale_feed=True))
                any_stale = True
                continue
            last_aware = last_ts.replace(tzinfo=timezone.utc) if last_ts.tzinfo is None else last_ts
            lag = (now - last_aware).total_seconds()
            # On historical sample data the lag is months; STALE_FEED only fires
            # in wallclock mode. In latest_event mode we report lag transparently
            # but do not raise a false alarm.
            stale = (settings.today_anchor == "wallclock"
                     and lag > settings.stale_feed_minutes * 60)
            any_stale = any_stale or stale
            stores.append(StoreHealth(
                store_id=store_id,
                last_event_at=last_aware.isoformat(),
                lag_seconds=round(lag, 1),
                stale_feed=stale,
            ))

    status = "ok" if db_up and not any_stale else "degraded"
    return HealthResponse(
        status=status,
        database="up" if db_up else "down",
        service=settings.service_name,
        stores=stores,
        generated_at=now.isoformat(),
    )
