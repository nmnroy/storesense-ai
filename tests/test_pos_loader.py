# PROMPT: "Test parse_pos_csv on the new line-item POS export: a basket is the set
#   of rows sharing the same order_time (NOT order_id), value = sum(total_amount),
#   num_items = row count, brands collected and top_brand by line GMV, timestamp
#   IST->UTC, store id canonicalised."
# CHANGES MADE: order_id is now a line-item id; grouping is by (store, order_time).
#   Two rows at the same order_time collapse into one basket; a third at a later
#   time is a separate basket.
from __future__ import annotations

from app.pos_loader import parse_pos_csv

CSV = """order_id,order_date,order_time,store_id,product_id,brand_name,total_amount
1,10-04-2026,12:15:05,ST1008,111,Faces Canada,300
2,10-04-2026,12:15:05,ST1008,222,Maybelline,200
3,10-04-2026,13:41:55,store_1008,333,Good Vibes,50
"""


def test_basket_grouped_by_order_time(tmp_path):
    p = tmp_path / "pos.csv"
    p.write_text(CSV)
    baskets = parse_pos_csv(str(p))
    assert len(baskets) == 2                     # two distinct order_times

    first = baskets[0]
    assert first.num_items == 2                  # two line items
    assert first.basket_value_inr == 500.0       # 300 + 200
    assert first.top_brand == "Faces Canada"     # higher line GMV
    assert set(first.brands) == {"Faces Canada", "Maybelline"}
    assert first.store_id == "ST1008"
    # 12:15:05 IST -> 06:45:05 UTC
    assert (first.timestamp.hour, first.timestamp.minute) == (6, 45)


def test_store_code_canonicalised(tmp_path):
    p = tmp_path / "pos.csv"
    p.write_text(CSV)
    baskets = parse_pos_csv(str(p))
    # the 13:41 row used "store_1008" -> must canonicalise to ST1008
    assert baskets[1].store_id == "ST1008"
