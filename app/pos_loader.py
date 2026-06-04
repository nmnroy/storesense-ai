"""Parse the Purplle line-item POS export into one row per basket.

The raw CSV is line-item level (one row per SKU). Per the challenge brief a basket
is the set of rows sharing the same `order_time` (within a store) — `order_id` is a
line-item id, NOT a basket id. A basket's value is Σ total_amount, its size is the
row count, and we keep the brand list + dominant brand (by line GMV) which the seed
uses to send a converting visitor to a *plausible* zone before buying.

Pure stdlib csv so the API image needs no pandas.
"""
from __future__ import annotations

import csv
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.store_config import canonical_store_id


@dataclass
class Basket:
    transaction_id: str
    store_id: str
    timestamp: datetime           # tz-aware UTC
    basket_value_inr: float
    num_items: int
    brands: list[str] = field(default_factory=list)
    top_brand: str | None = None
    salesperson: str | None = None

    @property
    def dominant_dep(self) -> str | None:    # back-compat alias for older callers
        return self.top_brand


def _f(x) -> float:
    try:
        return float(x)
    except (ValueError, TypeError):
        return 0.0


def parse_pos_csv(path: str, tz_offset_hours: float = 5.5) -> list[Basket]:
    """Return baskets. POS times are local (IST, +05:30); we store UTC."""
    tz = timezone(timedelta(hours=tz_offset_hours))

    value: dict[str, float] = defaultdict(float)
    items: dict[str, int] = defaultdict(int)
    brand_gmv: dict[str, Counter] = defaultdict(Counter)
    meta: dict[str, dict] = {}

    with open(path, newline="", encoding="utf-8", errors="replace") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            date_s = (row.get("order_date") or "").strip()
            time_s = (row.get("order_time") or "").strip()
            store = canonical_store_id(row.get("store_id") or "ST1008")
            if not time_s:
                continue
            # basket key = store + date + order_time (rows sharing it = one basket)
            key = f"{store}|{date_s}|{time_s}"
            val = _f(row.get("total_amount") or row.get("GMV") or 0)
            value[key] += val
            items[key] += 1
            brand = (row.get("brand_name") or "").strip()
            if brand:
                brand_gmv[key][brand] += max(val, 0.0)
            if key not in meta:
                try:
                    local = datetime.strptime(f"{date_s} {time_s}", "%d-%m-%Y %H:%M:%S")
                    ts = local.replace(tzinfo=tz).astimezone(timezone.utc)
                except ValueError:
                    ts = datetime.now(timezone.utc)
                meta[key] = {
                    "store_id": store, "timestamp": ts,
                    "salesperson": (row.get("salesperson_name") or "").strip() or None,
                }

    baskets: list[Basket] = []
    for key, m in meta.items():
        counts = brand_gmv[key]
        brands = [b for b, _ in counts.most_common()]
        top = brands[0] if brands else None
        baskets.append(Basket(
            transaction_id=key,
            store_id=m["store_id"],
            timestamp=m["timestamp"],
            basket_value_inr=round(value[key], 2),
            num_items=items[key],
            brands=brands,
            top_brand=top,
            salesperson=m["salesperson"],
        ))
    baskets.sort(key=lambda b: b.timestamp)
    return baskets
