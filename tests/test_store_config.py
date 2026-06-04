# PROMPT: "Test the multi-store registry + zone-role derivation: store ids
#   canonicalise (store_1076 -> ST1076), both stores resolve, billing/revenue/
#   excluded zones derive from zone_type/is_revenue_zone, and an unknown store
#   returns a safe empty config instead of raising."
# CHANGES MADE: Pinned the canonicaliser and the registry default; asserted Store
#   2's BOH zone lands in excluded (not revenue) via zone_type.
from __future__ import annotations

from app.store_config import (canonical_store_id, get_all_store_ids,
                              get_default_store_id, get_store_config,
                              resolve_store_id)


def test_canonical_store_id():
    assert canonical_store_id("store_1076") == "ST1076"
    assert canonical_store_id("st1008") == "ST1008"
    assert canonical_store_id("ST1008") == "ST1008"
    assert canonical_store_id("") == ""


def test_registry_lists_both_stores():
    ids = get_all_store_ids()
    assert "ST1008" in ids and "ST2042" in ids
    assert get_default_store_id() == "ST1008"


def test_zone_role_derivation():
    c1 = get_store_config("ST1008")
    assert c1.billing_zones == {"S1_BILLING"}
    assert "S1_MAKEUP_1" in c1.revenue_zones
    assert "S1_BILLING" not in c1.revenue_zones          # billing tracked separately

    c2 = get_store_config("ST2042")
    assert "S2_BOH" in c2.excluded_zones                 # back-of-house excluded
    assert "S2_BOH" not in c2.revenue_zones


def test_alias_resolution_and_unknown_store():
    assert resolve_store_id("store_2042") == "ST2042"
    # unknown store id -> canonicalised, config still valid (empty)
    cfg = get_store_config("ST9999")
    assert cfg.store_id == "ST9999"
    assert cfg.revenue_zones == []
