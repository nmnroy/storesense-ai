"""GET /stores/{id}/metrics — today's headline numbers, computed live."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics import aggregate
from app.config import get_settings
from app.models import (Demographics, DemographicsResponse, GroupStats,
                        MetricsResponse, QueueStats, QueueStatsResponse,
                        ReentryStats, StaffFilter, ZoneDwell)
from app.store_config import StoreConfig
from app.timeutil import anchor_now, day_bounds, is_within_hours


def build_demographics(agg) -> Demographics:
    return Demographics(
        gender_distribution=agg.gender_dist,
        age_bucket_distribution=agg.age_bucket_dist,
        face_hidden_pct=agg.face_hidden_pct,
        sample_size=agg.unique_visitors,
    )


def build_queue_stats(agg) -> QueueStats:
    return QueueStats(
        current_queue_depth=agg.current_queue_depth,
        avg_wait_s=agg.avg_wait_s,
        p90_wait_s=agg.p90_wait_s,
        abandonment_rate=agg.abandonment_rate,
        avg_queue_position=agg.avg_queue_position,
        total_queue_events=agg.total_queue,
        completed=agg.queue_completed,
        abandoned=agg.queue_abandoned,
    )


def build_group_stats(agg) -> GroupStats:
    return GroupStats(
        grouped_visitor_share=agg.grouped_visitor_share,
        avg_group_size=agg.avg_group_size,
        num_groups=len(agg.groups),
    )


async def compute_metrics(session: AsyncSession, cfg: StoreConfig,
                          store_id: str) -> MetricsResponse:
    settings = get_settings()
    anchor = await anchor_now(session, store_id, cfg.timezone)
    start, end, local_day = day_bounds(anchor, cfg.timezone)
    agg = await aggregate(session, cfg, store_id, start, end)

    zones = [
        ZoneDwell(zone_id=z, zone_name=cfg.zone_name(z),
                  avg_dwell_s=za.avg_dwell_s, visits=za.visits)
        for z, za in sorted(agg.zones.items())
    ]
    return MetricsResponse(
        store_id=store_id,
        date=local_day.isoformat(),
        unique_visitors=agg.unique_visitors,
        converted_visitors=len(agg.converted),
        conversion_rate=agg.conversion_rate,
        avg_dwell_per_zone=zones,
        current_queue_depth=agg.current_queue_depth,
        abandonment_rate=agg.abandonment_rate,
        total_baskets=agg.baskets,
        total_gmv_inr=agg.gmv_inr,
        is_open=is_within_hours(anchor, cfg.timezone, cfg.open_time, cfg.close_time),
        data_confidence=agg.unique_visitors >= settings.min_sessions_for_confidence,
        demographics=build_demographics(agg),
        queue=build_queue_stats(agg),
        groups=build_group_stats(agg),
        top_brands=agg.top_brands,
        staff_filter=StaffFilter(
            staff_events=agg.staff_events,
            customer_events=agg.customer_events,
            staff_exclusion_rate=agg.staff_exclusion_rate),
        reentry=ReentryStats(
            re_entries=agg.re_entries,
            returning_visitors=agg.returning_visitors,
            re_entry_rate=agg.re_entry_rate),
        generated_at=datetime.now(timezone.utc).isoformat(),
    )


async def compute_demographics(session: AsyncSession, cfg: StoreConfig,
                               store_id: str) -> DemographicsResponse:
    anchor = await anchor_now(session, store_id, cfg.timezone)
    start, end, local_day = day_bounds(anchor, cfg.timezone)
    agg = await aggregate(session, cfg, store_id, start, end)
    return DemographicsResponse(
        store_id=store_id, date=local_day.isoformat(),
        demographics=build_demographics(agg),
        generated_at=datetime.now(timezone.utc).isoformat(),
    )


async def compute_queue(session: AsyncSession, cfg: StoreConfig,
                        store_id: str) -> QueueStatsResponse:
    anchor = await anchor_now(session, store_id, cfg.timezone)
    start, end, local_day = day_bounds(anchor, cfg.timezone)
    agg = await aggregate(session, cfg, store_id, start, end)
    return QueueStatsResponse(
        store_id=store_id, date=local_day.isoformat(),
        queue=build_queue_stats(agg),
        generated_at=datetime.now(timezone.utc).isoformat(),
    )
