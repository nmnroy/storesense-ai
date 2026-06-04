"""GET /stores/{id}/heatmap — per-zone visit frequency + avg dwell, normalised
0-100 for grid rendering. Flags low data confidence when the window has fewer
than `min_sessions_for_confidence` sessions."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics import aggregate
from app.config import get_settings
from app.models import HeatmapCell, HeatmapResponse
from app.store_config import StoreConfig
from app.timeutil import anchor_now, day_bounds


async def compute_heatmap(session: AsyncSession, cfg: StoreConfig,
                          store_id: str) -> HeatmapResponse:
    settings = get_settings()
    anchor = await anchor_now(session, store_id, cfg.timezone)
    start, end, local_day = day_bounds(anchor, cfg.timezone)
    agg = await aggregate(session, cfg, store_id, start, end)

    # Intensity blends visit frequency and dwell (both normalised), so a zone that
    # is briefly popular ranks below one with sustained attention.
    max_visits = max((za.visits for za in agg.zones.values()), default=0)
    max_dwell = max((za.avg_dwell_s for za in agg.zones.values()), default=0.0)

    cells: list[HeatmapCell] = []
    # include every revenue zone, even zero-traffic ones (honest empty cells)
    for zone_id in cfg.revenue_zones:
        za = agg.zones.get(zone_id)
        visits = za.visits if za else 0
        dwell = za.avg_dwell_s if za else 0.0
        v_norm = (visits / max_visits) if max_visits else 0.0
        d_norm = (dwell / max_dwell) if max_dwell else 0.0
        intensity = round(100 * (0.6 * v_norm + 0.4 * d_norm), 1)
        cells.append(HeatmapCell(zone_id=zone_id, zone_name=cfg.zone_name(zone_id),
                                 visits=visits, avg_dwell_s=dwell, intensity=intensity))

    cells.sort(key=lambda c: c.intensity, reverse=True)
    return HeatmapResponse(
        store_id=store_id,
        date=local_day.isoformat(),
        cells=cells,
        data_confidence=agg.unique_visitors >= settings.min_sessions_for_confidence,
        sessions_in_window=agg.unique_visitors,
    )
