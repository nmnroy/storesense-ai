# PROMPT: "Write a regression test for the backend-portability bug where a
#   DateTime(timezone=True) column returns AWARE datetimes on Postgres but NAIVE
#   on SQLite, so a Python-side comparison against a naive cutoff crashes on
#   Postgres only. Test the to_naive_utc normaliser used to fix it."
# CHANGES MADE: Authored after the live dashboard surfaced a 500 on /anomalies
#   under Postgres (SQLite tests had hidden it). This pins the normaliser so the
#   mixed offset-aware/offset-naive comparison can never regress.
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.timeutil import to_naive_utc


def test_to_naive_utc_strips_tz_and_converts():
    aware = datetime(2026, 4, 10, 20, 11, 0, tzinfo=timezone(timedelta(hours=5.5)))
    out = to_naive_utc(aware)
    assert out.tzinfo is None
    assert (out.hour, out.minute) == (14, 41)        # IST -> UTC


def test_to_naive_utc_passes_naive_through():
    naive = datetime(2026, 4, 10, 14, 41, 0)
    assert to_naive_utc(naive) == naive
    assert to_naive_utc(None) is None


def test_aware_and_naive_are_comparable_after_normalise():
    aware = datetime(2026, 4, 10, 16, 0, tzinfo=timezone.utc)   # like a Postgres value
    naive_cutoff = datetime(2026, 4, 10, 15, 30)               # like our computed cutoff
    # the bug was: `aware < naive_cutoff` raises TypeError. Normalised, it works.
    assert to_naive_utc(aware) > to_naive_utc(naive_cutoff)
