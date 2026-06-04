"""Event ingestion: per-event validation (discriminated union), in-batch +
cross-batch dedup, and idempotent upserts across three tables.

Design points the spec calls out:
  * Idempotent     -> ON CONFLICT DO NOTHING on each table's natural key
                      (event_uid / queue_event_id / (store,camera,track)).
  * Partial success -> one malformed event does NOT 5xx the batch; it is reported
                       in `errors` while the good events persist.
  * Structured error response.

The new schema has no single `event_id`, so idempotency keys are derived per
family (see app/models.py `.pk()` / `.to_row()`).
"""
from __future__ import annotations

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import dialect_name
from app.models import (Event, EventIn, IngestItemError, QueueEvent,
                        TrackIdentity)

_ADAPTER = TypeAdapter(EventIn)


def _insert_stmt(model, rows: list[dict], index_elements: list[str]):
    """Dialect-aware INSERT .. ON CONFLICT DO NOTHING (Postgres & SQLite)."""
    dn = dialect_name()
    if dn == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        return pg_insert(model).values(rows).on_conflict_do_nothing(
            index_elements=index_elements)
    if dn == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sq_insert
        return sq_insert(model).values(rows).on_conflict_do_nothing(
            index_elements=index_elements)
    from sqlalchemy import insert
    return insert(model).values(rows)


def _raw_id(raw) -> str | None:
    if not isinstance(raw, dict):
        return None
    return (raw.get("queue_event_id") or raw.get("id_token")
            or (str(raw.get("track_id")) if raw.get("track_id") is not None else None))


async def _flush(session: AsyncSession, model, rows_by_key: dict,
                 key_cols: list[str], existing_keys: set) -> int:
    """Insert the new rows for one table; return accepted count."""
    new_rows = [r for k, r in rows_by_key.items() if k not in existing_keys]
    if new_rows:
        await session.execute(_insert_stmt(model, new_rows, key_cols))
    return len(new_rows)


async def ingest_events(session: AsyncSession, raw_events: list[dict]) -> dict:
    received = len(raw_events)
    errors: list[IngestItemError] = []
    in_batch_dupes = 0

    # bucket per table, keyed by natural id (dedups in-batch: last wins)
    events: dict[str, dict] = {}
    queues: dict[str, dict] = {}
    idents: dict[tuple, dict] = {}

    for idx, raw in enumerate(raw_events):
        try:
            ev = _ADAPTER.validate_python(raw)
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {}
            loc = ".".join(str(p) for p in first.get("loc", ()))
            errors.append(IngestItemError(
                index=idx, event_id=_raw_id(raw),
                error=f"{loc}: {first.get('msg', 'invalid')}".strip(": ")))
            continue

        tgt = ev.target
        if tgt == "event":
            key = ev.pk()
            if key in events:
                in_batch_dupes += 1
            events[key] = ev.to_row()
        elif tgt == "queue":
            key = ev.pk()
            if key in queues:
                in_batch_dupes += 1
            queues[key] = ev.to_row()
        else:  # identity
            key = ev.pk()
            if key in idents:
                in_batch_dupes += 1
            idents[key] = ev.to_row()

    accepted = 0
    duplicates = in_batch_dupes

    if events:
        ids = list(events.keys())
        existing = set((await session.execute(
            select(Event.event_uid).where(Event.event_uid.in_(ids)))).scalars().all())
        duplicates += len(existing)
        accepted += await _flush(session, Event, events, ["event_uid"], existing)

    if queues:
        ids = list(queues.keys())
        existing = set((await session.execute(
            select(QueueEvent.queue_event_id).where(
                QueueEvent.queue_event_id.in_(ids)))).scalars().all())
        duplicates += len(existing)
        accepted += await _flush(session, QueueEvent, queues, ["queue_event_id"], existing)

    if idents:
        rows = list(idents.values())
        # composite-key existence check
        existing: set[tuple] = set()
        for r in rows:
            hit = (await session.execute(
                select(TrackIdentity.track_id).where(
                    TrackIdentity.store_id == r["store_id"],
                    TrackIdentity.camera_id == r["camera_id"],
                    TrackIdentity.track_id == r["track_id"]))).first()
            if hit:
                existing.add((r["store_id"], r["camera_id"], r["track_id"]))
        duplicates += len(existing)
        accepted += await _flush(
            session, TrackIdentity, idents,
            ["store_id", "camera_id", "track_id"], existing)

    if accepted:
        await session.commit()

    return {
        "received": received,
        "accepted": accepted,
        "duplicates": duplicates,
        "rejected": len(errors),
        "errors": errors,
    }
