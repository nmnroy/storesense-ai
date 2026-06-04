"""Time helpers, including the 'today anchor'.

The dataset is a single historical day (2026-04-10), but reviewers run this
months later. `today_anchor=latest_event` makes "today" mean *the day of the most
recent event for the store*, so /metrics is meaningful on the sample data without
any clock trickery. Set today_anchor=wallclock for a genuinely live deployment.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Event, PosTransaction, QueueEvent
from app.tz import to_naive_utc  # re-exported for existing call sites

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

__all__ = ["to_naive_utc", "anchor_now", "day_bounds", "local_clock", "is_within_hours"]


def _tz(name: str):
    if ZoneInfo is None:
        return timezone.utc
    try:
        return ZoneInfo(name)
    except Exception:
        return timezone.utc


async def anchor_now(session: AsyncSession, store_id: str, tz_name: str) -> datetime:
    """The reference 'now' for a store: latest event time, or wall clock."""
    settings = get_settings()
    if settings.today_anchor == "wallclock":
        return datetime.now(timezone.utc)
    # latest activity across ALL families, so a store with only queue events (or
    # only POS) still anchors to its real day rather than falling back to now.
    candidates = []
    for q in (
        select(func.max(Event.event_ts)).where(Event.store_id == store_id),
        select(func.max(QueueEvent.queue_join_ts)).where(QueueEvent.store_id == store_id),
        select(func.max(PosTransaction.timestamp)).where(PosTransaction.store_id == store_id),
    ):
        v = (await session.execute(q)).scalar_one_or_none()
        if v is not None:
            candidates.append(to_naive_utc(v))
    if not candidates:
        return datetime.now(timezone.utc)
    return max(candidates).replace(tzinfo=timezone.utc)


def day_bounds(anchor: datetime, tz_name: str) -> tuple[datetime, datetime, date]:
    """Start/end (UTC) of the local calendar day containing `anchor`."""
    tz = _tz(tz_name)
    local = anchor.astimezone(tz)
    local_day = local.date()
    start_local = datetime.combine(local_day, time.min, tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc), local_day


def local_clock(anchor: datetime, tz_name: str) -> time:
    return anchor.astimezone(_tz(tz_name)).timetz()


def is_within_hours(anchor: datetime, tz_name: str, open_t: time, close_t: time) -> bool:
    now_t = anchor.astimezone(_tz(tz_name)).time()
    return open_t <= now_t <= close_t
