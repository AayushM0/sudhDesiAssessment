from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest

from product_sync.attributes import add_attributes
from product_sync.config import load_config
from product_sync.resolver import resolve


REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def _cfg():
    return load_config(REPO_CONFIG)


def _cand_df(rows: list[dict]) -> pd.DataFrame:
    cols = [
        "farmer_row_id",
        "product_row_id",
        "tier",
        "tfidf",
        "fuzz",
        "score",
        "gate",
        "gate_reason",
        "cat_flag",
        "rank",
        "rejected_reason",
    ]
    if not rows:
        return pd.DataFrame(columns=cols)
    return pd.DataFrame(rows, columns=cols)


def _make_products(rows: list[dict], cfg) -> pd.DataFrame:
    return add_attributes(pd.DataFrame(rows), "products", cfg)


def _make_farmer(rows: list[dict], cfg) -> pd.DataFrame:
    return add_attributes(pd.DataFrame(rows), "farmer", cfg)


def test_resolve_clear_winner_matched():
    cfg = _cfg()
    products = _make_products([
        {"row_id": 10, "name": "Potato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC10"},
        {"row_id": 11, "name": "Tomato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC11"},
    ], cfg)
    farmer = _make_farmer([
        {"row_id": 2, "name": "Potatoe", "delivered": 5, "unit": "kg", "pack_size": 1},
    ], cfg)
    cands = _cand_df([
        {"farmer_row_id": 2, "product_row_id": 10, "tier": "FUZZY", "tfidf": 0.9, "fuzz": 97.0, "score": 95.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
        {"farmer_row_id": 2, "product_row_id": 11, "tier": "FUZZY", "tfidf": 0.6, "fuzz": 74.0, "score": 70.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 2, "rejected_reason": None},
    ])

    dec = resolve(cands, farmer, products, cfg)
    assert len(dec) == 1
    row = dec.iloc[0]
    assert row["status"] == "MATCHED"
    assert int(row["product_row_id"]) == 10
    assert row["margin"] == pytest.approx(25.0)
    assert row["reason_codes"] == []


def test_resolve_low_margin_and_low_score_and_below_review():
    cfg = _cfg()
    products = _make_products([
        {"row_id": 10, "name": "A", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC10"},
        {"row_id": 11, "name": "B", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC11"},
        {"row_id": 12, "name": "C", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC12"},
        {"row_id": 13, "name": "D", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC13"},
    ], cfg)
    farmer = _make_farmer([
        {"row_id": 2, "name": "Item One", "delivered": 1, "unit": "kg", "pack_size": 1},
        {"row_id": 3, "name": "Item Two", "delivered": 1, "unit": "kg", "pack_size": 1},
        {"row_id": 4, "name": "Item Three", "delivered": 1, "unit": "kg", "pack_size": 1},
    ], cfg)
    cands = _cand_df([
        # Row 2: 95 vs 92 -> LOW_MARGIN
        {"farmer_row_id": 2, "product_row_id": 10, "tier": "FUZZY", "tfidf": 0.9, "fuzz": 97.0, "score": 95.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
        {"farmer_row_id": 2, "product_row_id": 11, "tier": "FUZZY", "tfidf": 0.9, "fuzz": 93.0, "score": 92.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 2, "rejected_reason": None},
        # Row 3: 80 -> LOW_SCORE
        {"farmer_row_id": 3, "product_row_id": 12, "tier": "FUZZY", "tfidf": 0.8, "fuzz": 80.0, "score": 80.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
        # Row 4: 40 -> UNMATCHED (BELOW_REVIEW)
        {"farmer_row_id": 4, "product_row_id": 13, "tier": "FUZZY", "tfidf": 0.4, "fuzz": 40.0, "score": 40.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
    ])

    dec = resolve(cands, farmer, products, cfg).set_index("farmer_row_id")
    assert dec.loc[2, "status"] == "AMBIGUOUS"
    assert "LOW_MARGIN" in dec.loc[2, "reason_codes"]
    assert dec.loc[2, "product_row_id"] is None

    assert dec.loc[3, "status"] == "AMBIGUOUS"
    assert "LOW_SCORE" in dec.loc[3, "reason_codes"]
    assert dec.loc[3, "product_row_id"] is None

    assert dec.loc[4, "status"] == "UNMATCHED"
    assert "BELOW_REVIEW" in dec.loc[4, "reason_codes"]
    assert dec.loc[4, "product_row_id"] is None


def test_resolve_two_fuzzy_rows_same_sku_product_contested():
    cfg = _cfg()
    products = _make_products([
        {"row_id": 10, "name": "Potato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC10"},
    ], cfg)
    farmer = _make_farmer([
        {"row_id": 2, "name": "Potatoe", "delivered": 2, "unit": "kg", "pack_size": 1},
        {"row_id": 3, "name": "Potatos", "delivered": 3, "unit": "kg", "pack_size": 1},
    ], cfg)
    cands = _cand_df([
        {"farmer_row_id": 2, "product_row_id": 10, "tier": "FUZZY", "tfidf": 0.9, "fuzz": 97.0, "score": 95.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
        {"farmer_row_id": 3, "product_row_id": 10, "tier": "FUZZY", "tfidf": 0.9, "fuzz": 92.0, "score": 91.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
    ])

    dec = resolve(cands, farmer, products, cfg).set_index("farmer_row_id")
    assert dec.loc[2, "status"] == "MATCHED"
    assert int(dec.loc[2, "product_row_id"]) == 10
    assert dec.loc[3, "status"] == "AMBIGUOUS"
    assert dec.loc[3, "product_row_id"] is None
    assert "PRODUCT_CONTESTED" in dec.loc[3, "reason_codes"]


def test_resolve_partial_gate_with_high_score_capped_ambiguous():
    cfg = _cfg()
    products = _make_products([
        {"row_id": 10, "name": "Papaya", "variant": "1 pc", "size_qty": 1, "size_unit": "Piece", "item_code": "IC10"},
    ], cfg)
    farmer = _make_farmer([
        {"row_id": 2, "name": "Papaya", "delivered": 3, "unit": "kg", "pack_size": 1},
    ], cfg)
    cands = _cand_df([
        {"farmer_row_id": 2, "product_row_id": 10, "tier": "FUZZY", "tfidf": 1.0, "fuzz": 99.0, "score": 99.0, "gate": "PARTIAL", "gate_reason": "UNIT_KIND_SOFT", "cat_flag": None, "rank": 1, "rejected_reason": None},
    ])

    dec = resolve(cands, farmer, products, cfg).iloc[0]
    assert dec["status"] == "AMBIGUOUS"
    assert "UNIT_KIND_SOFT" in dec["reason_codes"]
    assert dec["product_row_id"] is None


def test_resolve_cat_flag_caps_matched_to_ambiguous():
    cfg = _cfg()
    products = _make_products([
        {"row_id": 10, "name": "Carrot", "variant": "500 g", "size_qty": 500, "size_unit": "gm", "category": "Not Used", "item_code": "IC10"},
    ], cfg)
    farmer = _make_farmer([
        {"row_id": 2, "name": "Carrot", "category": "Veg", "delivered": 2, "unit": "kg", "pack_size": 0.5},
    ], cfg)
    cands = _cand_df([
        {"farmer_row_id": 2, "product_row_id": 10, "tier": "FINGERPRINT", "tfidf": 1.0, "fuzz": 100.0, "score": 100.0, "gate": "OK", "gate_reason": None, "cat_flag": "CATEGORY_REVIEW_ONLY", "rank": 1, "rejected_reason": None},
    ])

    dec = resolve(cands, farmer, products, cfg).iloc[0]
    assert dec["status"] == "AMBIGUOUS"
    assert "CATEGORY_REVIEW_ONLY" in dec["reason_codes"]


def test_resolve_fractional_pack_count_flagged():
    cfg = _cfg()
    products = _make_products([
        {"row_id": 10, "name": "Onion", "variant": "400 g", "size_qty": 400, "size_unit": "gm", "item_code": "IC10"},
    ], cfg)
    farmer = _make_farmer([
        {"row_id": 2, "name": "Onion", "delivered": 1, "unit": "kg", "pack_size": 0.4},
    ], cfg)
    cands = _cand_df([
        {"farmer_row_id": 2, "product_row_id": 10, "tier": "FINGERPRINT", "tfidf": 1.0, "fuzz": 100.0, "score": 100.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
    ])

    dec = resolve(cands, farmer, products, cfg).iloc[0]
    assert dec["status"] == "AMBIGUOUS"
    assert "PACK_COUNT_FRACTIONAL" in dec["reason_codes"]


def test_resolve_duplicate_catalogue_skus_include_variant_label_in_alts():
    cfg = _cfg()
    products = _make_products([
        {"row_id": 10, "name": "Palak", "variant": "Organic Pack", "size_qty": 1, "size_unit": "Bundle", "item_code": "IC10"},
        {"row_id": 11, "name": "Palak", "variant": "Hydroponic Pack", "size_qty": 1, "size_unit": "Bundle", "item_code": "IC11"},
    ], cfg)
    farmer = _make_farmer([
        {"row_id": 2, "name": "Palak", "delivered": 4, "unit": "bundle", "pack_size": 1},
    ], cfg)
    cands = _cand_df([
        {"farmer_row_id": 2, "product_row_id": 10, "tier": "FINGERPRINT", "tfidf": 1.0, "fuzz": 100.0, "score": 100.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
        {"farmer_row_id": 2, "product_row_id": 11, "tier": "FINGERPRINT", "tfidf": 1.0, "fuzz": 100.0, "score": 100.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 2, "rejected_reason": None},
    ])

    dec = resolve(cands, farmer, products, cfg).iloc[0]
    assert dec["status"] == "AMBIGUOUS"
    assert "DUPLICATE_PRODUCT" in dec["reason_codes"]
    assert "IC10" in dec["alt_1"] and "Organic Pack" in dec["alt_1"]
    assert "IC11" in dec["alt_2"] and "Hydroponic Pack" in dec["alt_2"]


def test_resolve_duplicate_farmer_rows_both_ambiguous():
    cfg = _cfg()
    products = _make_products([
        {"row_id": 10, "name": "Tomato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC10"},
    ], cfg)
    farmer = _make_farmer([
        {"row_id": 2, "name": "Tomato", "delivered": 3, "unit": "kg", "pack_size": 1},
        {"row_id": 3, "name": "Tomato", "delivered": 5, "unit": "kg", "pack_size": 1},
    ], cfg)
    cands = _cand_df([
        {"farmer_row_id": 2, "product_row_id": 10, "tier": "FINGERPRINT", "tfidf": 1.0, "fuzz": 100.0, "score": 100.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
        {"farmer_row_id": 3, "product_row_id": 10, "tier": "FINGERPRINT", "tfidf": 1.0, "fuzz": 100.0, "score": 100.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
    ])

    dec = resolve(cands, farmer, products, cfg).set_index("farmer_row_id")
    assert dec.loc[2, "status"] == "AMBIGUOUS"
    assert dec.loc[3, "status"] == "AMBIGUOUS"
    assert "DUPLICATE_FARMER_ROW" in dec.loc[2, "reason_codes"]
    assert "DUPLICATE_FARMER_ROW" in dec.loc[3, "reason_codes"]


def test_resolve_blank_name_and_reconciliation():
    cfg = _cfg()
    products = _make_products([
        {"row_id": 10, "name": "Tomato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC10"},
    ], cfg)
    farmer = _make_farmer([
        {"row_id": 2, "name": "   ", "delivered": 1, "unit": "kg", "pack_size": 1},
        {"row_id": 3, "name": "Tomato", "delivered": 2, "unit": "kg", "pack_size": 1},
    ], cfg)
    cands = _cand_df([
        {"farmer_row_id": 3, "product_row_id": 10, "tier": "FINGERPRINT", "tfidf": 1.0, "fuzz": 100.0, "score": 100.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
    ])

    dec = resolve(cands, farmer, products, cfg).set_index("farmer_row_id")
    assert len(dec) == 2
    assert dec.loc[2, "status"] == "UNMATCHED"
    assert "NAME_BLANK" in dec.loc[2, "reason_codes"]
    assert dec.loc[3, "status"] == "MATCHED"


def test_resolve_no_candidate_and_empty_farmer():
    cfg = _cfg()
    products = _make_products([
        {"row_id": 10, "name": "Tomato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC10"},
    ], cfg)
    empty_farmer = _make_farmer([], cfg)
    assert resolve(_cand_df([]), empty_farmer, products, cfg).empty

    farmer = _make_farmer([
        {"row_id": 2, "name": "Dragonfruit", "delivered": 1, "unit": "kg", "pack_size": 1},
    ], cfg)
    dec = resolve(_cand_df([]), farmer, products, cfg).iloc[0]
    assert dec["status"] == "UNMATCHED"
    assert dec["reason_codes"] == ["NO_CANDIDATE"]


def test_resolve_id_alias_tiers_and_pack_size_missing():
    cfg = _cfg()
    products = _make_products([
        {"row_id": 10, "name": "Tomato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC10"},
        {"row_id": 11, "name": "Potato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC11"},
    ], cfg)
    farmer = _make_farmer([
        {"row_id": 2, "name": "Tamatar", "delivered": 2, "unit": "kg", "pack_size": 1},
        {"row_id": 3, "name": "Aloo", "delivered": 2, "unit": "kg", "pack_size": None},
    ], cfg)
    cands = _cand_df([
        {"farmer_row_id": 2, "product_row_id": 10, "tier": "ALIAS", "tfidf": 1.0, "fuzz": 95.0, "score": 95.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
        {"farmer_row_id": 3, "product_row_id": 11, "tier": "ID", "tfidf": 1.0, "fuzz": 100.0, "score": 100.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
    ])

    dec = resolve(cands, farmer, products, cfg).set_index("farmer_row_id")
    assert dec.loc[2, "status"] == "MATCHED"
    assert int(dec.loc[2, "product_row_id"]) == 10
    assert dec.loc[3, "status"] == "AMBIGUOUS"
    assert "PACK_SIZE_MISSING" in dec.loc[3, "reason_codes"]


def test_resolve_fuzzy_duplicate_top2_and_colliding_certain_and_reassigned():
    cfg = _cfg()
    products = _make_products([
        {"row_id": 10, "name": "Palak", "variant": "A", "size_qty": 1, "size_unit": "Bundle", "item_code": "IC10"},
        {"row_id": 11, "name": "Palak", "variant": "B", "size_qty": 1, "size_unit": "Bundle", "item_code": "IC11"},
        {"row_id": 12, "name": "Potato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC12"},
        {"row_id": 13, "name": "Sweet Potato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC13"},
    ], cfg)
    farmer = _make_farmer([
        {"row_id": 2, "name": "Palak Fresh", "delivered": 1, "unit": "bundle", "pack_size": 1},
        {"row_id": 3, "name": "Potato", "delivered": 1, "unit": "kg", "pack_size": 1},
        {"row_id": 4, "name": "Potatoe", "delivered": 1, "unit": "kg", "pack_size": 1},
    ], cfg)
    # Use require_unique_farmer_rows=False so row 3 & 4 aren't blocked by dup farmer check
    cfg_no_dup = replace(cfg, safety=replace(cfg.safety, require_unique_farmer_rows=False))
    cands = _cand_df([
        # Row 2: fuzzy top-2 share same fingerprint & size -> DUPLICATE_PRODUCT
        {"farmer_row_id": 2, "product_row_id": 10, "tier": "FUZZY", "tfidf": 0.9, "fuzz": 95.0, "score": 96.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
        {"farmer_row_id": 2, "product_row_id": 11, "tier": "FUZZY", "tfidf": 0.8, "fuzz": 88.0, "score": 88.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 2, "rejected_reason": None},
        # Row 3 (FINGERPRINT -> 12) vs Row 4 (FUZZY -> 12 best, 13 alt) -> Row 4 REASSIGNED to 13
        {"farmer_row_id": 3, "product_row_id": 12, "tier": "FINGERPRINT", "tfidf": 1.0, "fuzz": 100.0, "score": 100.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
        {"farmer_row_id": 4, "product_row_id": 12, "tier": "FUZZY", "tfidf": 0.9, "fuzz": 97.0, "score": 95.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
        {"farmer_row_id": 4, "product_row_id": 13, "tier": "FUZZY", "tfidf": 0.7, "fuzz": 75.0, "score": 73.5, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 2, "rejected_reason": None},
    ])

    dec = resolve(cands, farmer, products, cfg_no_dup).set_index("farmer_row_id")
    assert dec.loc[2, "status"] == "AMBIGUOUS"
    assert "DUPLICATE_PRODUCT" in dec.loc[2, "reason_codes"]

    assert dec.loc[3, "status"] == "MATCHED"
    assert int(dec.loc[3, "product_row_id"]) == 12

    assert dec.loc[4, "status"] == "AMBIGUOUS"
    assert "REASSIGNED" in dec.loc[4, "reason_codes"]
    assert dec.loc[4, "alt_1"].startswith("13:")


def test_resolve_two_certain_rows_colliding_both_ambiguous():
    cfg = replace(_cfg(), safety=replace(_cfg().safety, require_unique_farmer_rows=False))
    products = _make_products([
        {"row_id": 10, "name": "Tomato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "item_code": "IC10"},
    ], cfg)
    farmer = _make_farmer([
        {"row_id": 2, "name": "Tomato", "delivered": 1, "unit": "kg", "pack_size": 1},
        {"row_id": 3, "name": "Tomato Local", "delivered": 2, "unit": "kg", "pack_size": 1},
    ], cfg)
    cands = _cand_df([
        {"farmer_row_id": 2, "product_row_id": 10, "tier": "FINGERPRINT", "tfidf": 1.0, "fuzz": 100.0, "score": 100.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
        {"farmer_row_id": 3, "product_row_id": 10, "tier": "FINGERPRINT", "tfidf": 1.0, "fuzz": 100.0, "score": 100.0, "gate": "OK", "gate_reason": None, "cat_flag": None, "rank": 1, "rejected_reason": None},
    ])

    dec = resolve(cands, farmer, products, cfg).set_index("farmer_row_id")
    assert dec.loc[2, "status"] == "AMBIGUOUS"
    assert dec.loc[3, "status"] == "AMBIGUOUS"
    assert "PRODUCT_CONTESTED" in dec.loc[2, "reason_codes"]
    assert "PRODUCT_CONTESTED" in dec.loc[3, "reason_codes"]
