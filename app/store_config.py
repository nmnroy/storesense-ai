"""Store layout + multi-store registry.

Loads `data/stores.json` (the registry) and each store's layout file, and exposes
the bits the API's business logic needs: which zones are billing, which are
revenue (the funnel/heatmap "product" zones), which are excluded, store hours, and
the brand->zone map the seed uses.

Zone roles are now derived from the prescribed-schema fields `zone_type` and
`is_revenue_zone` (not the old `is_billing`/`exclude_from_metrics` flags, though
those are still honoured as a fallback).

`canonical_store_id` reconciles the inconsistent store identifiers in the upstream
event schema (entry/exit carry `store_code` like "store_1076"; zone/queue carry
`store_id` like "ST1076"). Both must collapse to one canonical id or cross-family
metrics for that store silently read zero.

Kept dependency-light (stdlib json) so the API image stays slim.
"""
from __future__ import annotations

import json
import os
import re
from datetime import time
from functools import lru_cache

_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
_REGISTRY_PATH = os.getenv("STORES_REGISTRY_PATH", os.path.join(_DATA_DIR, "stores.json"))
# Back-compat single-store entry point (older callers / tests).
_DEFAULT_LAYOUT_PATH = os.getenv("STORE_LAYOUT_PATH", os.path.join(_DATA_DIR, "store_1_layout.json"))

_STORE_CODE_RE = re.compile(r"^store_0*(\d+)$", re.IGNORECASE)


def canonical_store_id(raw: str | None) -> str:
    """Normalise any store identifier to its canonical `ST####` form.

    'store_1076' -> 'ST1076', 'st1008' -> 'ST1008', 'ST1008' -> 'ST1008'.
    Unknown shapes are upper-cased and returned as-is (never raises)."""
    if not raw:
        return ""
    s = str(raw).strip()
    m = _STORE_CODE_RE.match(s)
    if m:
        return f"ST{m.group(1)}"
    return s.upper()


class StoreConfig:
    def __init__(self, raw: dict):
        self.raw = raw
        self.store_id: str = canonical_store_id(raw.get("store_id") or raw.get("store_code") or "ST1008")
        self.store_name: str = raw.get("store_name", self.store_id)
        self.timezone: str = raw.get("timezone", "Asia/Kolkata")
        self.has_pos: bool = raw.get("has_pos", True)
        # raw store codes that map to this store_id (e.g. "store_1008")
        self.store_code_aliases: list[str] = list(raw.get("store_code_aliases", []))

        billing, revenue, excluded = set(), set(), set()
        zone_names: dict[str, str] = {}
        zone_types: dict[str, str] = {}
        for cam in raw.get("cameras", []):
            for z in cam.get("zones", []):
                zid = z["zone_id"]
                ztype = (z.get("zone_type") or "").upper()
                zone_names[zid] = z.get("zone_name", zid)
                zone_types[zid] = ztype
                is_billing = ztype == "BILLING" or z.get("is_billing")
                is_revenue = bool(z.get("is_revenue_zone"))
                is_excluded = (z.get("exclude_from_metrics") or z.get("staff_only")
                               or ztype in ("EXCLUDED", "BOH"))
                if is_billing:
                    billing.add(zid)
                elif is_revenue:
                    revenue.add(zid)
                if is_excluded:
                    excluded.add(zid)

        self.zone_names = zone_names
        self.zone_types = zone_types
        self.billing_zones = billing or {"BILLING"}
        self.excluded_zones = excluded
        # revenue (product) zones = customer-facing browsing zones used by the
        # funnel/heatmap. Billing is revenue-bearing but tracked separately.
        self.revenue_zones = sorted(revenue)

        hours = raw.get("open_hours", {"open": "11:00", "close": "22:00"})
        self.open_time = _parse_time(hours.get("open", "11:00"))
        self.close_time = _parse_time(hours.get("close", "22:00"))
        self.brand_to_zone: dict[str, str] = raw.get("brand_to_zone", {})

    # Old call sites referred to `product_zones`; keep them working.
    @property
    def product_zones(self) -> list[str]:
        return self.revenue_zones

    def zone_name(self, zone_id: str) -> str:
        return self.zone_names.get(zone_id, zone_id)


def _parse_time(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


# ── Registry ──────────────────────────────────────────────────────────────────
@lru_cache
def _registry() -> dict:
    try:
        with open(_REGISTRY_PATH) as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {"default_store_id": "ST1008",
                "stores": [{"store_id": "ST1008", "layout": "store_1_layout.json"}]}


@lru_cache
def _alias_index() -> dict[str, str]:
    """Map every known raw store code/alias -> canonical store_id."""
    idx: dict[str, str] = {}
    for s in _registry().get("stores", []):
        sid = canonical_store_id(s.get("store_id"))
        idx[sid.lower()] = sid
        idx[canonical_store_id(sid).lower()] = sid
        for alias in s.get("store_code_aliases", []):
            idx[str(alias).lower()] = sid
            idx[canonical_store_id(alias).lower()] = sid
    return idx


def resolve_store_id(raw: str | None) -> str:
    """Canonicalise + map through registry aliases to a known store_id."""
    if not raw:
        return get_default_store_id()
    canon = canonical_store_id(raw)
    return _alias_index().get(str(raw).lower()) or _alias_index().get(canon.lower()) or canon


def get_default_store_id() -> str:
    reg = _registry()
    if reg.get("default_store_id"):
        return canonical_store_id(reg["default_store_id"])
    stores = reg.get("stores", [])
    return canonical_store_id(stores[0]["store_id"]) if stores else "ST1008"


def get_all_store_ids() -> list[str]:
    return [canonical_store_id(s["store_id"]) for s in _registry().get("stores", [])]


@lru_cache
def get_store_config(store_id: str | None = None) -> StoreConfig:
    """Return the StoreConfig for a canonical store_id (default store if None).

    Accepts a raw path too, for back-compat with the old single-file call style:
    if `store_id` ends in .json it is treated as a layout path.
    """
    if store_id and str(store_id).endswith(".json"):
        return _load_layout_file(store_id)

    sid = resolve_store_id(store_id) if store_id else get_default_store_id()
    for s in _registry().get("stores", []):
        if canonical_store_id(s["store_id"]) == sid:
            layout = s.get("layout")
            path = layout if os.path.isabs(layout or "") else os.path.join(_DATA_DIR, layout)
            return _load_layout_file(path)
    # Unknown store: a minimal, empty-but-valid config so the API still answers.
    return StoreConfig({"store_id": sid, "billing_zones": ["BILLING"]})


@lru_cache
def _load_layout_file(path: str) -> StoreConfig:
    try:
        with open(path) as fh:
            return StoreConfig(json.load(fh))
    except FileNotFoundError:
        return StoreConfig({"store_id": "ST1008", "billing_zones": ["BILLING"]})
