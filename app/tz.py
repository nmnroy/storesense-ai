"""Leaf time helper with NO app imports (so models.py and timeutil.py can both
use it without a circular import).

`to_naive_utc` is the single funnel every timestamp passes through. It matters for
backend portability: a DateTime column comes back timezone-AWARE from PostgreSQL
but NAIVE from SQLite, so any Python-side comparison that mixes a DB value with a
locally-built datetime must normalise both here, or Postgres raises "can't compare
offset-naive and offset-aware". We store and compare in naive-UTC throughout.
"""
from __future__ import annotations

from datetime import datetime, timezone


def to_naive_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt
