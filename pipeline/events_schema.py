"""Builders for the prescribed event families.

These produce dicts that match, field-for-field, the schema the API ingests (see
resources/sample_events*.jsonl). Keeping them as pure functions means the
SessionManager stays free of schema details and the shapes are unit-testable.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta


def store_code_for(store_id: str) -> str:
    """ST1008 -> store_1008 (the entry/exit family uses the store_code spelling)."""
    s = store_id.strip()
    if s.upper().startswith("ST") and s[2:].isdigit():
        return f"store_{s[2:]}"
    return s.lower()


def build_entry_exit(kind: str, *, id_token: str, store_id: str, camera_id: str,
                     ts: datetime, is_staff: bool, demo: dict,
                     group_id=None, group_size=None) -> dict:
    return {
        "event_type": kind,                       # "entry" | "exit"
        "id_token": id_token,
        "store_code": store_code_for(store_id),
        "camera_id": camera_id,
        "event_timestamp": ts.isoformat(),
        "is_staff": bool(is_staff),
        "gender_pred": demo.get("gender"),
        "age_pred": demo.get("age"),
        "age_bucket": demo.get("age_bucket"),
        "is_face_hidden": demo.get("is_face_hidden", False),
        "group_id": group_id,
        "group_size": group_size,
    }


def build_zone(kind: str, *, track_id: int, store_id: str, camera_id: str,
               zone, ts: datetime, hotspot: tuple, demo: dict) -> dict:
    return {
        "event_type": kind,                       # "zone_entered" | "zone_exited"
        "track_id": track_id,
        "store_id": store_id,
        "camera_id": camera_id,
        "zone_id": zone.zone_id,
        "zone_name": zone.zone_name,
        "zone_type": zone.zone_type,
        "is_revenue_zone": "Yes" if zone.is_revenue_zone else "No",
        "event_time": ts.isoformat(),
        "zone_hotspot_x": round(hotspot[0], 2),
        "zone_hotspot_y": round(hotspot[1], 2),
        "gender": demo.get("gender"),
        "age": demo.get("age"),
        "age_bucket": demo.get("age_bucket"),
    }


def build_queue(*, store_id: str, camera_id: str, zone, track_id: int,
                join_ts: datetime, exit_ts: datetime, wait_seconds: int,
                position: int, abandoned: bool, hotspot: tuple, demo: dict) -> dict:
    served = None if abandoned else join_ts + timedelta(seconds=wait_seconds)
    return {
        "queue_event_id": str(uuid.uuid4()),
        "event_type": "queue_abandoned" if abandoned else "queue_completed",
        "track_id": track_id,
        "store_id": store_id,
        "camera_id": camera_id,
        "zone_id": zone.zone_id,
        "zone_name": zone.zone_name,
        "zone_type": "BILLING",
        "is_revenue_zone": "Yes" if zone.is_revenue_zone else "No",
        "queue_join_ts": join_ts.isoformat(),
        "queue_served_ts": served.isoformat() if served else None,
        "queue_exit_ts": exit_ts.isoformat(),
        "wait_seconds": int(wait_seconds),
        "queue_position_at_join": int(position),
        "abandoned": bool(abandoned),
        "zone_hotspot_x": round(hotspot[0], 2),
        "zone_hotspot_y": round(hotspot[1], 2),
        "gender": demo.get("gender"),
        "age": demo.get("age"),
        "age_bucket": demo.get("age_bucket"),
    }
