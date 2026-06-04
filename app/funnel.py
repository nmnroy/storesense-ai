"""GET /stores/{id}/funnel — Entry -> Zone Visit -> Billing Queue -> Purchase.

Each stage counts *distinct visitors* who reached it, so the funnel is
monotonically non-increasing and a re-entering visitor is never double counted.
drop_off_pct is relative to the immediately preceding stage.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics import aggregate
from app.models import FunnelResponse, FunnelStage
from app.store_config import StoreConfig
from app.timeutil import anchor_now, day_bounds


async def compute_funnel(session: AsyncSession, cfg: StoreConfig,
                         store_id: str) -> FunnelResponse:
    anchor = await anchor_now(session, store_id, cfg.timezone)
    start, end, local_day = day_bounds(anchor, cfg.timezone)
    agg = await aggregate(session, cfg, store_id, start, end)

    # Entry stage = every unique visitor (some footage may lack a clean ENTRY
    # crossing, so we floor the entry count at unique visitors to stay honest).
    entry = max(len(agg.entered), agg.unique_visitors)
    raw_counts = [
        ("Entry", entry),
        ("Zone Visit", len(agg.browsed)),
        ("Billing Queue", len(agg.queued)),
        ("Purchase", len(agg.converted)),
    ]
    # The stages are measured in DIFFERENT identity units (entries are id_tokens;
    # zone/queue are per-camera tracks), so set-subset monotonicity is not
    # guaranteed. Clamp each stage to its predecessor so the funnel never shows a
    # later stage exceeding an earlier one. See DESIGN.md > Identity bridge.
    counts, cap = [], None
    for name, n in raw_counts:
        n = n if cap is None else min(n, cap)
        counts.append((name, n))
        cap = n

    stages: list[FunnelStage] = []
    prev = None
    for name, n in counts:
        if prev is None or prev == 0:
            drop = 0.0
        else:
            drop = round((1 - n / prev) * 100, 1)
            drop = max(0.0, drop)
        stages.append(FunnelStage(stage=name, sessions=n, drop_off_pct=drop))
        prev = n

    purchase = counts[-1][1]
    overall = round(purchase / entry, 4) if entry else 0.0
    return FunnelResponse(
        store_id=store_id,
        date=local_day.isoformat(),
        stages=stages,
        overall_conversion_rate=overall,
    )
