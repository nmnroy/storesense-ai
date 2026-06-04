"""Read-only observability endpoints that surface REAL ingested data:

  * /stores/{id}/events/recent — the latest actual events (entry/zone/queue) for a
    live event-stream panel. No fabricated events; if the store has none, the list
    is empty.
  * /stores/{id}/cameras — per-camera event counts + last-seen, derived from the
    real events, joined with the cameras declared in the store layout. FPS / frame
    telemetry is NOT collected, so it is returned as null and the dashboard shows
    "Telemetry not enabled" rather than inventing a number.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (CameraStat, CamerasResponse, Event, QueueEvent,
                        RecentEvent, RecentEventsResponse)
from app.store_config import StoreConfig
from app.timeutil import anchor_now, day_bounds
from app.tz import to_naive_utc

_LABEL = {
    "entry": ("GOOD", "ENTRY"),
    "exit": ("INFO", "EXIT"),
    "zone_entered": ("INFO", "ZONE_ENTER"),
    "zone_exited": ("INFO", "ZONE_EXIT"),
    "queue_completed": ("GOOD", "PURCHASE"),
    "queue_abandoned": ("WARN", "QUEUE_ABANDON"),
}


def _iso(dt) -> str | None:
    dt = to_naive_utc(dt)
    return dt.isoformat() if dt else None


async def compute_recent_events(session: AsyncSession, store_id: str,
                                limit: int = 40) -> RecentEventsResponse:
    rows = (await session.execute(
        select(Event).where(Event.store_id == store_id)
        .order_by(Event.event_ts.desc()).limit(limit))).scalars().all()
    qrows = (await session.execute(
        select(QueueEvent).where(QueueEvent.store_id == store_id)
        .order_by(QueueEvent.queue_join_ts.desc()).limit(limit))).scalars().all()

    merged: list[tuple] = []
    for e in rows:
        sev, tag = _LABEL.get(e.event_type, ("INFO", e.event_type.upper()))
        who = e.id_token or (e.zone_name or e.zone_id) or ""
        merged.append((e.event_ts, RecentEvent(
            ts=_iso(e.event_ts) or "", event_type=e.event_type,
            label=f"{tag} {who}".strip(), camera_id=e.camera_id, severity=sev)))
    for q in qrows:
        sev, tag = _LABEL.get(q.event_type, ("INFO", q.event_type.upper()))
        merged.append((q.queue_join_ts, RecentEvent(
            ts=_iso(q.queue_join_ts) or "", event_type=q.event_type,
            label=f"{tag} (wait {q.wait_seconds}s)", camera_id=q.camera_id, severity=sev)))

    merged.sort(key=lambda t: t[0], reverse=True)
    events = [re for _, re in merged[:limit]]
    return RecentEventsResponse(
        store_id=store_id, events=events,
        generated_at=datetime.now(timezone.utc).isoformat())


async def compute_cameras(session: AsyncSession, cfg: StoreConfig,
                          store_id: str) -> CamerasResponse:
    anchor = await anchor_now(session, store_id, cfg.timezone)
    start, end, _ = day_bounds(anchor, cfg.timezone)
    s, e = to_naive_utc(start), to_naive_utc(end)

    counts: dict[str, int] = {}
    last: dict[str, datetime] = {}
    for model, tcol in ((Event, Event.event_ts), (QueueEvent, QueueEvent.queue_join_ts)):
        res = await session.execute(
            select(model.camera_id, func.count(), func.max(tcol))
            .where(model.store_id == store_id, tcol >= s, tcol < e)
            .group_by(model.camera_id))
        for cam, n, mx in res.all():
            if not cam:
                continue
            counts[cam] = counts.get(cam, 0) + int(n)
            mx = to_naive_utc(mx)
            if mx and (cam not in last or mx > last[cam]):
                last[cam] = mx

    # declared cameras from the layout (authoritative list + role)
    declared = [(c["camera_id"], c.get("role"))
                for c in cfg.raw.get("cameras", []) if c.get("camera_id")]
    seen = {cid for cid, _ in declared}
    for cam in counts:                      # any camera seen in data but not declared
        if cam not in seen:
            declared.append((cam, None))

    cams = []
    for cid, role in declared:
        n = counts.get(cid, 0)
        cams.append(CameraStat(
            camera_id=cid, role=role, event_count=n,
            last_event_at=last[cid].isoformat() if cid in last else None,
            active=n > 0, fps=None,
            status="ONLINE" if n > 0 else "NO_DATA"))
    return CamerasResponse(
        store_id=store_id, cameras=cams, fps_telemetry_enabled=False,
        generated_at=datetime.now(timezone.utc).isoformat())
