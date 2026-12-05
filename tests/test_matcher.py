from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from product_sync.attributes import add_attributes
from product_sync.config import load_config
from product_sync.matcher import build_candidates, category_flag, gate, match_tier1_fingerprint
from product_sync.models import Size
import pandas as pd


REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def _cfg():
    return load_config(REPO_CONFIG)


def test_gate_conflict_and_multi_qty_flags():
    cfg = _cfg()
    s_ok = Size(250.0, "g", "mass", "structured", None)
    s_multi = Size(None, None, None, "name", "MULTI_QTY")
    s_conflict = Size(None, None, None, "structured", "SIZE_CONFLICT")

    assert gate(s_multi, s_ok, cfg) == ("PARTIAL", "SIZE_CONFLICT")
    assert gate(s_ok, s_conflict, cfg) == ("PARTIAL", "SIZE_CONFLICT")


def test_gate_same_unit_equal_and_mismatch():
    cfg = _cfg()
    s_250 = Size(250.0, "g", "mass", "structured", None)
    s_250_name = Size(250.0, "g", "mass", "name", None)
    s_500 = Size(500.0, "g", "mass", "structured", None)

    assert gate(s_250, s_250_name, cfg) == ("OK", None)
    assert gate(s_250, s_500, cfg) == ("REJECTED", "SIZE_MISMATCH")


def test_gate_unit_family_mismatch_and_soft_kind_pairs():
    cfg = _cfg()
    s_mass = Size(500.0, "g", "mass", "structured", None)
    s_vol = Size(250.0, "ml", "volume", "structured", None)
    s_pcs = Size(1.0, "pcs", "count", "structured", None)
    s_bundle = Size(1.0, "bundle", "count", "structured", None)
    s_punnet = Size(1.0, "punnet", "count", "structured", None)

    # mass vs volume -> REJECTED UNIT_FAMILY_MISMATCH
    assert gate(s_mass, s_vol, cfg) == ("REJECTED", "UNIT_FAMILY_MISMATCH")
    # volume vs count -> REJECTED UNIT_FAMILY_MISMATCH
    assert gate(s_vol, s_pcs, cfg) == ("REJECTED", "UNIT_FAMILY_MISMATCH")
    # mass vs count (in soft_kind_pairs) -> PARTIAL UNIT_KIND_SOFT
    assert gate(s_mass, s_pcs, cfg) == ("PARTIAL", "UNIT_KIND_SOFT")
    # both count with distinct base_unit -> PARTIAL UNIT_KIND_SOFT
    assert gate(s_pcs, s_bundle, cfg) == ("PARTIAL", "UNIT_KIND_SOFT")
    assert gate(s_bundle, s_punnet, cfg) == ("PARTIAL", "UNIT_KIND_SOFT")


def test_gate_one_sided_and_neither_size():
    cfg = _cfg()
    s_250 = Size(250.0, "g", "mass", "structured", None)
    s_none = Size(None, None, None, "none", None)

    # cap_ambiguous (default)
    assert gate(s_250, s_none, cfg) == ("PARTIAL", "SIZE_UNCONFIRMED")
    assert gate(s_none, s_250, cfg) == ("PARTIAL", "SIZE_UNCONFIRMED")

    # allow
    cfg_allow = replace(cfg, matching=replace(cfg.matching, size_policy="allow"))
    assert gate(s_250, s_none, cfg_allow) == ("OK", None)
    assert gate(s_none, s_250, cfg_allow) == ("OK", None)

    # neither has size
    assert gate(s_none, s_none, cfg) == ("OK", None)


def test_match_tier1_fingerprint_palak_and_raw_banana():
    cfg = _cfg()
    products = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Palak / Spinach - Natural", "variant": "1 Bundle", "size_qty": 1, "size_unit": "Bundle"},
            {"row_id": 3, "name": "Raw Banana (For Curry) - Natural", "variant": "1 Piece", "size_qty": 1, "size_unit": "Piece"},
        ]),
        "products",
        cfg,
    )
    farmer = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Palak", "delivered": 5, "unit": "bundle", "pack_size": 1},
            {"row_id": 3, "name": "Raw Banana", "delivered": 10, "unit": "pcs", "pack_size": 1},
        ]),
        "farmer",
        cfg,
    )

    cands = match_tier1_fingerprint(products, farmer, cfg)
    assert len(cands) == 2

    row2 = cands[cands["farmer_row_id"] == 2].iloc[0]
    assert int(row2["product_row_id"]) == 2
    assert row2["tier"] == "FINGERPRINT"
    assert row2["score"] == 100.0
    assert row2["tfidf"] == 1.0
    assert row2["fuzz"] == 100.0
    assert row2["gate"] == "OK"
    assert row2["gate_reason"] is None
    assert int(row2["rank"]) == 1

    row3 = cands[cands["farmer_row_id"] == 3].iloc[0]
    assert int(row3["product_row_id"]) == 3
    assert row3["tier"] == "FINGERPRINT"
    assert row3["score"] == 100.0


def test_match_tier1_fingerprint_beetroot_does_not_match_kanji_drink():
    cfg = _cfg()
    products = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Kanji Traditional Drink (Beetroot)", "variant": "250 ml", "size_qty": 250, "size_unit": "ml"},
        ]),
        "products",
        cfg,
    )
    farmer = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Beetroot Ooty", "delivered": 2, "unit": "kg", "pack_size": 0.5},
        ]),
        "farmer",
        cfg,
    )

    cands = match_tier1_fingerprint(products, farmer, cfg)
    assert cands.empty


def test_match_tier1_fingerprint_returns_both_duplicate_skus():
    cfg = _cfg()
    products = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Palak / Spinach - Natural", "variant": "A", "size_qty": 1, "size_unit": "Bundle"},
            {"row_id": 3, "name": "Palak - Natural", "variant": "B", "size_qty": 1, "size_unit": "Bundle"},
        ]),
        "products",
        cfg,
    )
    farmer = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Palak", "delivered": 4, "unit": "bundle", "pack_size": 1},
        ]),
        "farmer",
        cfg,
    )

    cands = match_tier1_fingerprint(products, farmer, cfg)
    assert len(cands) == 2
    assert set(cands["product_row_id"].tolist()) == {2, 3}


def test_category_flag_mismatch_and_review_only():
    cfg = _cfg()
    assert category_flag("Vegetables", "Not Used", cfg) == "CATEGORY_REVIEW_ONLY"
    assert category_flag("Vegetables", "  Not Used  ", cfg) == "CATEGORY_REVIEW_ONLY"
    assert category_flag("Vegetables", "Veggies", cfg) is None

    cfg_map = replace(
        cfg,
        category=replace(
            cfg.category,
            category_map={"Vegetables": ("Veggies & Fruits",), "Fruits": ("Veggies & Fruits",)},
        ),
    )
    assert category_flag("Vegetables", "Dairy", cfg_map) == "CATEGORY_MISMATCH"
    assert category_flag("Vegetables", "Veggies & Fruits", cfg_map) is None
    assert category_flag("UnknownCat", "Dairy", cfg_map) is None


def test_build_candidates_tier3_fuzzy_potatoe_vs_potato():
    cfg = _cfg()
    products = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Potato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "category": "Veg"},
            {"row_id": 3, "name": "Tomato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "category": "Veg"},
        ]),
        "products",
        cfg,
    )
    farmer = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Potatoe", "category": "Veg", "delivered": 5, "unit": "kg", "pack_size": 1},
        ]),
        "farmer",
        cfg,
    )

    cands = build_candidates(products, farmer, Path("aliases.csv"), cfg)
    assert not cands.empty
    f2 = cands[cands["farmer_row_id"] == 2].sort_values("rank")
    top = f2.iloc[0]
    assert int(top["product_row_id"]) == 2
    assert top["tier"] == "FUZZY"
    assert int(top["rank"]) == 1
    assert float(top["score"]) >= cfg.matching.review_threshold
    assert top["gate"] == "OK"


def test_build_candidates_records_best_rejected_for_rose_apple_size_mismatch():
    cfg = _cfg()
    products = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Rose Apple", "variant": "500 g", "size_qty": 500, "size_unit": "gm", "category": "Fruit"},
            {"row_id": 3, "name": "Rose Apple", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "category": "Fruit"},
        ]),
        "products",
        cfg,
    )
    farmer = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Rose Apple", "category": "Fruit", "delivered": 1, "unit": "kg", "pack_size": 0.25},
        ]),
        "farmer",
        cfg,
    )

    cands = build_candidates(products, farmer, Path("aliases.csv"), cfg)
    assert cands.empty
    best_rej = cands.attrs.get("best_rejected", {})
    assert 2 in best_rej
    rej_pid, rej_score, rej_reason = best_rej[2]
    assert rej_pid in {2, 3}
    assert rej_score > 0
    assert rej_reason == "SIZE_MISMATCH"


def test_build_candidates_empty_farmer_returns_empty_dataframe():
    cfg = _cfg()
    products = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Potato", "variant": "1 kg", "size_qty": 1, "size_unit": "kg"},
        ]),
        "products",
        cfg,
    )
    farmer = add_attributes(pd.DataFrame(columns=["row_id", "name", "delivered", "unit", "pack_size"]), "farmer", cfg)

    cands = build_candidates(products, farmer, Path("aliases.csv"), cfg)
    assert cands.empty
    assert list(cands.columns) == [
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


def test_build_candidates_tier0_id_matches_before_fingerprint_and_fuzzy():
    cfg = _cfg()
    products = add_attributes(
        pd.DataFrame([
            {"row_id": 10, "name": "Totally Different Name", "variant": "1 kg", "size_qty": 1, "size_unit": "kg", "id": " SKU-42 "},
            {"row_id": 11, "name": "Palak", "variant": "1 Bundle", "size_qty": 1, "size_unit": "Bundle", "id": ""},
        ]),
        "products",
        cfg,
    )
    farmer = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Palak", "delivered": 5, "unit": "bundle", "pack_size": 1, "id": "sku-42"},
        ]),
        "farmer",
        cfg,
    )

    cands = build_candidates(products, farmer, None, cfg)
    assert len(cands) == 1
    row = cands.iloc[0]
    assert int(row["farmer_row_id"]) == 2
    assert int(row["product_row_id"]) == 10
    assert row["tier"] == "ID"
    assert float(row["score"]) == 100.0
    assert row["gate"] == "OK"
    assert row["gate_reason"] is None


def test_build_candidates_tier2_alias_and_gate_override(tmp_path: Path, caplog):
    cfg = _cfg()
    aliases_path = tmp_path / "aliases.csv"
    aliases_path.write_text(
        "farmer_name,product_name\n"
        "Bhindi,Okra\n"
        "Lauki,Bottle Gourd\n",
        encoding="utf-8",
    )
    products = add_attributes(
        pd.DataFrame([
            {"row_id": 10, "name": "Okra - Natural", "variant": "500 g", "size_qty": 500, "size_unit": "gm"},
            {"row_id": 11, "name": "Bottle Gourd", "variant": "1 kg", "size_qty": 1, "size_unit": "kg"},
        ]),
        "products",
        cfg,
    )
    farmer = add_attributes(
        pd.DataFrame([
            {"row_id": 2, "name": "Bhindi", "delivered": 4, "unit": "kg", "pack_size": 0.5},
            {"row_id": 3, "name": "Lauki", "delivered": 2, "unit": "kg", "pack_size": 0.5},
        ]),
        "farmer",
        cfg,
    )

    with caplog.at_level("WARNING"):
        cands = build_candidates(products, farmer, aliases_path, cfg)

    r2 = cands[cands["farmer_row_id"] == 2]
    assert len(r2) == 1
    assert int(r2.iloc[0]["product_row_id"]) == 10
    assert r2.iloc[0]["tier"] == "ALIAS"
    assert float(r2.iloc[0]["score"]) == float(cfg.matching.alias_score_cap)
    assert float(r2.iloc[0]["fuzz"]) == float(cfg.matching.alias_score_cap)
    assert float(r2.iloc[0]["tfidf"]) == 1.0
    assert r2.iloc[0]["gate"] == "OK"
    assert pd.isna(r2.iloc[0]["gate_reason"])

    r3 = cands[cands["farmer_row_id"] == 3]
    assert len(r3) == 1
    assert int(r3.iloc[0]["product_row_id"]) == 11
    assert r3.iloc[0]["tier"] == "ALIAS"
    assert r3.iloc[0]["gate"] == "OK"
    assert r3.iloc[0]["gate_reason"] == "ALIAS_GATE_OVERRIDE"
    assert any("ALIAS_GATE_OVERRIDE" in rec.message for rec in caplog.records)

