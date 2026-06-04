"""GET /stores/{id}/anomalies — active operational anomalies with severity and a
concrete suggested_action an on-shift manager can act on.

Detectors:
  * BILLING_QUEUE_SPIKE  — current queue depth >= threshold
  * CONVERSION_DROP      — today's conversion materially below the trailing avg
  * DEAD_ZONE            — a product zone with no visits for N minutes (while open)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics import aggregate
from app.config import get_settings
from app.models import Anomaly, AnomaliesResponse, Event
from app.store_config import StoreConfig
from app.timeutil import anchor_now, day_bounds, is_within_hours, to_naive_utc


async def _conversion_history(session: AsyncSession, cfg: StoreConfig, store_id: str,
                              anchor: datetime, days: int) -> list[float]:
    rates: list[float] = []
    for d in range(1, days + 1):
        ref = anchor - timedelta(days=d)
        start, end, _ = day_bounds(ref, cfg.timezone)
        agg = await aggregate(session, cfg, store_id, start, end)
        if agg.unique_visitors > 0:
            rates.append(agg.conversion_rate)
    return rates


async def compute_anomalies(session: AsyncSession, cfg: StoreConfig,
                            store_id: str) -> AnomaliesResponse:
    settings = get_settings()
    anchor = await anchor_now(session, store_id, cfg.timezone)
    start, end, _ = day_bounds(anchor, cfg.timezone)
    agg = await aggregate(session, cfg, store_id, start, end)
    open_now = is_within_hours(anchor, cfg.timezone, cfg.open_time, cfg.close_time)
    anomalies: list[Anomaly] = []

    # 1) Billing queue spike
    qd = agg.current_queue_depth
    if qd >= settings.queue_spike_depth:
        sev = "CRITICAL" if qd >= settings.queue_spike_depth + 3 else "WARN"
        anomalies.append(Anomaly(
            type="BILLING_QUEUE_SPIKE", severity=sev, zone_id="BILLING",
            detail=f"Billing queue depth is {qd} (threshold {settings.queue_spike_depth}).",
            suggested_action="Open an additional billing counter / call floor staff to assist.",
            observed_at=anchor.isoformat(),
        ))

    # 2) Conversion drop vs trailing average
    history = await _conversion_history(session, cfg, store_id, anchor,
                                        settings.anomaly_lookback_days)
    if len(history) >= 2:
        baseline = sum(history) / len(history)
        if baseline > 0 and agg.conversion_rate < (1 - settings.conversion_drop_pct) * baseline:
            drop = round((1 - agg.conversion_rate / baseline) * 100, 1)
            anomalies.append(Anomaly(
                type="CONVERSION_DROP", severity="WARN" if drop < 50 else "CRITICAL",
                detail=(f"Conversion {agg.conversion_rate:.1%} is {drop}% below the "
                        f"{len(history)}-day average {baseline:.1%}."),
                suggested_action="Check staffing on the floor and POS uptime; review queue abandonment.",
                observed_at=anchor.isoformat(),
            ))
    else:
        anomalies.append(Anomaly(
            type="CONVERSION_DROP", severity="INFO",
            detail="Insufficient history (<2 days) to baseline conversion.",
            suggested_action="Accumulate more days of events to enable drop detection.",
            observed_at=anchor.isoformat(),
        ))

    # 3) Dead zones (only meaningful while the store is open)
    if open_now:
        cutoff = anchor - timedelta(minutes=settings.dead_zone_minutes)
        rows = await session.execute(
            select(Event.zone_id, func.max(Event.event_ts))
            .where(Event.store_id == store_id,
                   Event.event_type == "zone_entered",
                   Event.event_ts >= to_naive_utc(start),
                   Event.event_ts < to_naive_utc(end))
            .group_by(Event.zone_id)
        )
        # max(event_ts) is aware on Postgres, naive on SQLite -> normalise both.
        last_visit = {z: to_naive_utc(t) for z, t in rows.all() if z}
        cutoff_naive = to_naive_utc(cutoff)
        for zone_id in cfg.revenue_zones:
            lv = last_visit.get(zone_id)
            if lv is None or lv < cutoff_naive:
                mins = settings.dead_zone_minutes
                anomalies.append(Anomaly(
                    type="DEAD_ZONE", severity="WARN", zone_id=zone_id,
                    detail=f"No visits to {zone_id} in the last {mins} min.",
                    suggested_action=f"Verify the camera covering {zone_id} is live; "
                                     "consider re-merchandising or a promo to draw traffic.",
                    observed_at=anchor.isoformat(),
                ))

    return AnomaliesResponse(
        store_id=store_id,
        anomalies=anomalies,
        generated_at=datetime.now(timezone.utc).isoformat(),
    )
