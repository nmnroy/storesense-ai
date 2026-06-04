"""ORM tables and Pydantic schemas for the prescribed event schema.

The pipeline emits — and this API ingests — three event families plus an identity
link record:

  * entry / exit          — person-level, keyed on `id_token` (a Re-ID identity)
  * zone_entered/_exited   — track-level, keyed on `track_id` (per-camera int)
  * queue_completed/_abandoned — billing-queue interval records (own uuid)
  * identity_link          — the side-channel `(store,camera,track_id) -> id_token`
                             map our pipeline emits so analytics can stitch the
                             track-keyed families back to a person.

Field names are inconsistent across the upstream families (store_code vs store_id,
event_timestamp vs event_time vs queue_*_ts, gender_pred vs gender). Pydantic
normalises them at the edge via AliasChoices; everything downstream sees one
canonical internal shape. All timestamps are stored naive-UTC (see app/tz.py).
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Literal, Union

from pydantic import (AliasChoices, BaseModel, ConfigDict, Field,
                      field_validator)
from sqlalchemy import (Boolean, DateTime, Float, Index, Integer, JSON,
                        Numeric, String, func)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.store_config import canonical_store_id
from app.tz import to_naive_utc


def _uid(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:32]


# ─────────────────────────────────────────────────────────────────────────────
# ORM
# ─────────────────────────────────────────────────────────────────────────────
class Event(Base):
    """entry/exit and zone_entered/zone_exited — one wide, mostly-nullable table.

    `id_token` is set for entry/exit (person identity); `track_id` is set for zone
    events (per-camera track). They are bridged via TrackIdentity.
    """
    __tablename__ = "events"

    event_uid: Mapped[str] = mapped_column(String(32), primary_key=True)
    store_id: Mapped[str] = mapped_column(String(32), index=True)
    event_type: Mapped[str] = mapped_column(String(24), index=True)
    camera_id: Mapped[str] = mapped_column(String(64))
    id_token: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    track_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    event_ts: Mapped[datetime] = mapped_column(DateTime, index=True)
    is_staff: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # zone context (zone events)
    zone_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    zone_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    zone_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    is_revenue_zone: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    zone_hotspot_x: Mapped[float | None] = mapped_column(Float, nullable=True)
    zone_hotspot_y: Mapped[float | None] = mapped_column(Float, nullable=True)
    # demographics
    gender: Mapped[str | None] = mapped_column(String(8), nullable=True)
    age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    age_bucket: Mapped[str | None] = mapped_column(String(16), nullable=True)
    is_face_hidden: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # groups (entry/exit)
    group_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    group_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_events_store_ts", "store_id", "event_ts"),
        Index("ix_events_store_token", "store_id", "id_token"),
        Index("ix_events_store_track", "store_id", "track_id"),
    )


class QueueEvent(Base):
    """queue_completed / queue_abandoned — an interval record per billing visit."""
    __tablename__ = "queue_events"

    queue_event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    store_id: Mapped[str] = mapped_column(String(32), index=True)
    event_type: Mapped[str] = mapped_column(String(24))
    camera_id: Mapped[str] = mapped_column(String(64))
    track_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    zone_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    zone_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    zone_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    is_revenue_zone: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    queue_join_ts: Mapped[datetime] = mapped_column(DateTime, index=True)
    queue_served_ts: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    queue_exit_ts: Mapped[datetime] = mapped_column(DateTime)
    wait_seconds: Mapped[int] = mapped_column(Integer, default=0)
    queue_position_at_join: Mapped[int] = mapped_column(Integer, default=0)
    abandoned: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    zone_hotspot_x: Mapped[float | None] = mapped_column(Float, nullable=True)
    zone_hotspot_y: Mapped[float | None] = mapped_column(Float, nullable=True)
    gender: Mapped[str | None] = mapped_column(String(8), nullable=True)
    age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    age_bucket: Mapped[str | None] = mapped_column(String(16), nullable=True)
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_queue_store_join", "store_id", "queue_join_ts"),)


class TrackIdentity(Base):
    """Side-channel link from a per-camera track to a person id_token."""
    __tablename__ = "track_identity"

    store_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    camera_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    track_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    id_token: Mapped[str] = mapped_column(String(64), index=True)
    first_seen: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_seen: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())


class PosTransaction(Base):
    """One row per basket (rows sharing order_time), aggregated from line items."""
    __tablename__ = "pos_transactions"

    transaction_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    store_id: Mapped[str] = mapped_column(String(32), index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, index=True)
    basket_value_inr: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    num_items: Mapped[int] = mapped_column(Integer, default=0)
    top_brand: Mapped[str | None] = mapped_column(String(64), nullable=True)
    brands: Mapped[list] = mapped_column(JSON, default=list)
    salesperson: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raw: Mapped[dict] = mapped_column(JSON, default=dict)


# ─────────────────────────────────────────────────────────────────────────────
# Pydantic — ingest (discriminated union on event_type)
# ─────────────────────────────────────────────────────────────────────────────
def _yes_no_to_bool(v):
    if isinstance(v, bool) or v is None:
        return v
    return str(v).strip().lower() in ("yes", "true", "1", "y")


class _Base(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    @field_validator("store_id", mode="before", check_fields=False)
    @classmethod
    def _canon_store(cls, v):
        return canonical_store_id(v) if v is not None else v


class EntryExitIn(_Base):
    event_type: Literal["entry", "exit"]
    id_token: str = Field(min_length=1, max_length=64)
    store_id: str = Field(validation_alias=AliasChoices("store_id", "store_code"))
    camera_id: str = Field(max_length=64)
    event_ts: datetime = Field(validation_alias=AliasChoices(
        "event_ts", "event_timestamp", "event_time"))
    is_staff: bool = False
    gender: str | None = Field(default=None, validation_alias=AliasChoices("gender", "gender_pred"))
    age: int | None = Field(default=None, validation_alias=AliasChoices("age", "age_pred"))
    age_bucket: str | None = None
    is_face_hidden: bool | None = None
    group_id: str | None = None
    group_size: int | None = None

    @field_validator("event_ts", mode="after")
    @classmethod
    def _naive(cls, v):
        return to_naive_utc(v)

    @property
    def target(self) -> str:
        return "event"

    def pk(self) -> str:
        return _uid(self.event_type, self.store_id, self.id_token, self.event_ts.isoformat())

    def to_row(self) -> dict:
        return {
            "event_uid": self.pk(), "store_id": self.store_id,
            "event_type": self.event_type, "camera_id": self.camera_id,
            "id_token": self.id_token, "track_id": None, "event_ts": self.event_ts,
            "is_staff": self.is_staff, "zone_id": None, "zone_name": None,
            "zone_type": None, "is_revenue_zone": None,
            "zone_hotspot_x": None, "zone_hotspot_y": None,
            "gender": self.gender, "age": self.age, "age_bucket": self.age_bucket,
            "is_face_hidden": self.is_face_hidden, "group_id": self.group_id,
            "group_size": self.group_size, "raw": self.model_dump(mode="json"),
        }


class ZoneIn(_Base):
    event_type: Literal["zone_entered", "zone_exited"]
    track_id: int
    store_id: str
    camera_id: str = Field(max_length=64)
    zone_id: str
    zone_name: str | None = None
    zone_type: str | None = None
    is_revenue_zone: bool | None = None
    event_ts: datetime = Field(validation_alias=AliasChoices(
        "event_ts", "event_time", "event_timestamp"))
    zone_hotspot_x: float | None = None
    zone_hotspot_y: float | None = None
    gender: str | None = Field(default=None, validation_alias=AliasChoices("gender", "gender_pred"))
    age: int | None = Field(default=None, validation_alias=AliasChoices("age", "age_pred"))
    age_bucket: str | None = None

    _revenue = field_validator("is_revenue_zone", mode="before")(lambda v: _yes_no_to_bool(v))

    @field_validator("event_ts", mode="after")
    @classmethod
    def _naive(cls, v):
        return to_naive_utc(v)

    @property
    def target(self) -> str:
        return "event"

    def pk(self) -> str:
        return _uid(self.event_type, self.store_id, self.camera_id,
                    self.track_id, self.zone_id, self.event_ts.isoformat())

    def to_row(self) -> dict:
        return {
            "event_uid": self.pk(), "store_id": self.store_id,
            "event_type": self.event_type, "camera_id": self.camera_id,
            "id_token": None, "track_id": self.track_id, "event_ts": self.event_ts,
            "is_staff": False, "zone_id": self.zone_id, "zone_name": self.zone_name,
            "zone_type": self.zone_type, "is_revenue_zone": self.is_revenue_zone,
            "zone_hotspot_x": self.zone_hotspot_x, "zone_hotspot_y": self.zone_hotspot_y,
            "gender": self.gender, "age": self.age, "age_bucket": self.age_bucket,
            "is_face_hidden": None, "group_id": None, "group_size": None,
            "raw": self.model_dump(mode="json"),
        }


class QueueIn(_Base):
    queue_event_id: str = Field(min_length=1, max_length=64)
    event_type: Literal["queue_completed", "queue_abandoned"]
    track_id: int | None = None
    store_id: str
    camera_id: str = Field(max_length=64)
    zone_id: str | None = None
    zone_name: str | None = None
    zone_type: str | None = None
    is_revenue_zone: bool | None = None
    queue_join_ts: datetime
    queue_served_ts: datetime | None = None
    queue_exit_ts: datetime
    wait_seconds: int = 0
    queue_position_at_join: int = 0
    abandoned: bool = False
    zone_hotspot_x: float | None = None
    zone_hotspot_y: float | None = None
    gender: str | None = Field(default=None, validation_alias=AliasChoices("gender", "gender_pred"))
    age: int | None = Field(default=None, validation_alias=AliasChoices("age", "age_pred"))
    age_bucket: str | None = None

    _revenue = field_validator("is_revenue_zone", mode="before")(lambda v: _yes_no_to_bool(v))

    @field_validator("queue_join_ts", "queue_served_ts", "queue_exit_ts", mode="after")
    @classmethod
    def _naive(cls, v):
        return to_naive_utc(v)

    @property
    def target(self) -> str:
        return "queue"

    def pk(self) -> str:
        return self.queue_event_id

    def to_row(self) -> dict:
        return {
            "queue_event_id": self.queue_event_id, "store_id": self.store_id,
            "event_type": self.event_type, "camera_id": self.camera_id,
            "track_id": self.track_id, "zone_id": self.zone_id,
            "zone_name": self.zone_name, "zone_type": self.zone_type,
            "is_revenue_zone": self.is_revenue_zone,
            "queue_join_ts": self.queue_join_ts, "queue_served_ts": self.queue_served_ts,
            "queue_exit_ts": self.queue_exit_ts, "wait_seconds": self.wait_seconds,
            "queue_position_at_join": self.queue_position_at_join,
            "abandoned": self.abandoned, "zone_hotspot_x": self.zone_hotspot_x,
            "zone_hotspot_y": self.zone_hotspot_y, "gender": self.gender,
            "age": self.age, "age_bucket": self.age_bucket,
            "raw": self.model_dump(mode="json"),
        }


class IdentityLinkIn(_Base):
    event_type: Literal["identity_link"]
    store_id: str = Field(validation_alias=AliasChoices("store_id", "store_code"))
    camera_id: str = Field(max_length=64)
    track_id: int
    id_token: str = Field(min_length=1, max_length=64)
    first_seen: datetime | None = None
    last_seen: datetime | None = None

    @field_validator("first_seen", "last_seen", mode="after")
    @classmethod
    def _naive(cls, v):
        return to_naive_utc(v)

    @property
    def target(self) -> str:
        return "identity"

    def pk(self) -> tuple:
        return (self.store_id, self.camera_id, self.track_id)

    def to_row(self) -> dict:
        return {
            "store_id": self.store_id, "camera_id": self.camera_id,
            "track_id": self.track_id, "id_token": self.id_token,
            "first_seen": self.first_seen, "last_seen": self.last_seen,
        }


EventIn = Annotated[
    Union[EntryExitIn, ZoneIn, QueueIn, IdentityLinkIn],
    Field(discriminator="event_type"),
]


class IngestItemError(BaseModel):
    index: int
    event_id: str | None = None
    error: str


class IngestResponse(BaseModel):
    received: int
    accepted: int
    duplicates: int
    rejected: int
    errors: list[IngestItemError] = Field(default_factory=list)
    trace_id: str


# ─────────────────────────────────────────────────────────────────────────────
# Pydantic — read models
# ─────────────────────────────────────────────────────────────────────────────
class ZoneDwell(BaseModel):
    zone_id: str
    zone_name: str | None = None
    avg_dwell_s: float
    visits: int


class Demographics(BaseModel):
    gender_distribution: dict[str, int] = Field(default_factory=dict)
    age_bucket_distribution: dict[str, int] = Field(default_factory=dict)
    face_hidden_pct: float = 0.0
    sample_size: int = 0


class QueueStats(BaseModel):
    current_queue_depth: int = 0
    avg_wait_s: float = 0.0
    p90_wait_s: float = 0.0
    abandonment_rate: float = 0.0
    avg_queue_position: float = 0.0
    total_queue_events: int = 0
    completed: int = 0
    abandoned: int = 0


class GroupStats(BaseModel):
    grouped_visitor_share: float = 0.0
    avg_group_size: float = 0.0
    num_groups: int = 0


class BrandGmv(BaseModel):
    brand: str
    gmv_inr: float
    baskets: int


class StaffFilter(BaseModel):
    staff_events: int = 0
    customer_events: int = 0
    staff_exclusion_rate: float = 0.0


class ReentryStats(BaseModel):
    re_entries: int = 0
    returning_visitors: int = 0
    re_entry_rate: float = 0.0


class MetricsResponse(BaseModel):
    store_id: str
    date: str
    unique_visitors: int
    converted_visitors: int
    conversion_rate: float
    avg_dwell_per_zone: list[ZoneDwell]
    current_queue_depth: int
    abandonment_rate: float
    total_baskets: int
    total_gmv_inr: float
    is_open: bool
    data_confidence: bool
    demographics: Demographics = Field(default_factory=Demographics)
    queue: QueueStats = Field(default_factory=QueueStats)
    groups: GroupStats = Field(default_factory=GroupStats)
    top_brands: list[BrandGmv] = Field(default_factory=list)
    staff_filter: StaffFilter = Field(default_factory=StaffFilter)
    reentry: ReentryStats = Field(default_factory=ReentryStats)
    generated_at: str


class FunnelStage(BaseModel):
    stage: str
    sessions: int
    drop_off_pct: float


class FunnelResponse(BaseModel):
    store_id: str
    date: str
    stages: list[FunnelStage]
    overall_conversion_rate: float


class HeatmapCell(BaseModel):
    zone_id: str
    zone_name: str | None = None
    visits: int
    avg_dwell_s: float
    intensity: float


class HeatmapResponse(BaseModel):
    store_id: str
    date: str
    cells: list[HeatmapCell]
    data_confidence: bool
    sessions_in_window: int


class Anomaly(BaseModel):
    type: str
    severity: str
    zone_id: str | None = None
    detail: str
    suggested_action: str
    observed_at: str


class AnomaliesResponse(BaseModel):
    store_id: str
    anomalies: list[Anomaly]
    generated_at: str


class StoreHealth(BaseModel):
    store_id: str
    last_event_at: str | None
    lag_seconds: float | None
    stale_feed: bool


class HealthResponse(BaseModel):
    status: str
    database: str
    service: str
    stores: list[StoreHealth]
    generated_at: str


class DemographicsResponse(BaseModel):
    store_id: str
    date: str
    demographics: Demographics
    generated_at: str


class QueueStatsResponse(BaseModel):
    store_id: str
    date: str
    queue: QueueStats
    generated_at: str


class RecentEvent(BaseModel):
    ts: str
    event_type: str
    label: str
    camera_id: str | None = None
    severity: str = "INFO"      # INFO | GOOD | WARN


class RecentEventsResponse(BaseModel):
    store_id: str
    events: list[RecentEvent]
    generated_at: str


class CameraStat(BaseModel):
    camera_id: str
    role: str | None = None
    event_count: int = 0
    last_event_at: str | None = None
    active: bool = False         # had events in the window (real)
    fps: float | None = None     # telemetry not enabled -> null
    status: str = "UNKNOWN"      # ONLINE (real activity) | IDLE | NO_DATA


class CamerasResponse(BaseModel):
    store_id: str
    cameras: list[CameraStat]
    fps_telemetry_enabled: bool = False
    generated_at: str
