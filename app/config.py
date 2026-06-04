"""Application configuration.

All tunables are environment-overridable (12-factor). Defaults are chosen so the
API runs with zero external services (SQLite) for local dev/tests, while
docker-compose injects a PostgreSQL DATABASE_URL for the production-shaped run.
"""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="", extra="ignore")

    # ── Storage ────────────────────────────────────────────────────────────
    # SQLite default => no infra needed locally. Compose overrides with Postgres.
    database_url: str = "sqlite+aiosqlite:///./store_intel.db"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_connect_retries: int = 10          # startup: wait for Postgres to accept
    db_connect_retry_delay_s: float = 1.5

    # ── Ingest ─────────────────────────────────────────────────────────────
    max_batch_size: int = 500             # POST /events/ingest hard cap

    # ── Business logic windows ───────────────────────────────────────────────
    conversion_window_s: int = 300        # visitor in BILLING <=5min before a basket => converted
    session_gap_s: int = 1800             # a visitor_id idle > this starts a new session
    dwell_emit_interval_s: int = 30       # ZONE_DWELL cadence (matches detection schema)

    # ── Anomaly thresholds ───────────────────────────────────────────────────
    queue_spike_depth: int = 5            # queue_depth >= this => BILLING_QUEUE_SPIKE
    dead_zone_minutes: int = 30           # no zone visits in N min => DEAD_ZONE
    conversion_drop_pct: float = 0.30     # today's conv-rate < (1-pct)*7day avg => CONVERSION_DROP
    anomaly_lookback_days: int = 7

    # ── Confidence / health ──────────────────────────────────────────────────
    low_confidence_threshold: float = 0.45   # events below this flagged, never dropped
    min_sessions_for_confidence: int = 20     # heatmap data_confidence flag
    stale_feed_minutes: int = 10              # /health STALE_FEED warning

    # ── Reference clock ──────────────────────────────────────────────────────
    # The dataset is a single historical day (2026-04-10). "Today" in the metrics
    # is anchored to the latest event in the store so the demo is meaningful even
    # though the wall clock is months later. Set to "wallclock" in true production.
    today_anchor: str = "latest_event"       # "latest_event" | "wallclock"

    service_name: str = "store-intelligence-api"
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
