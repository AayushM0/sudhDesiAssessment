from __future__ import annotations

import math
from pathlib import Path

import pandas as pd

from product_sync.attributes import (
    add_attributes,
    build_name_parts,
    extract_quantity,
    parse_unit_cell,
    resolve_size,
)
from product_sync.config import load_config


REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def _cfg():
    return load_config(REPO_CONFIG)


def test_structured_piece_matches_name_embedded():
    cfg = _cfg()
    s = resolve_size("Cauliflower, 1 pc", 1, "Piece", cfg)
    assert s.base_qty == 1.0
    assert s.base_unit == "pcs"
    assert s.kind == "count"
    assert s.source == "structured"
    assert s.flag is None


def test_structured_kg_converts_to_grams():
    cfg = _cfg()
    s = resolve_size("Yellow Capsicum", 0.25, "kg", cfg)
    assert s.base_qty == 250.0
    assert s.base_unit == "g"
    assert s.kind == "mass"
    assert s.source == "structured"
    assert s.flag is None


def test_bracketed_promo_in_name_does_not_conflict_with_structured():
    cfg = _cfg()
    s = resolve_size("Badami Mango - Natural  (Rs 799 / 5 kg)", 1, "kg", cfg)
    assert s.base_qty == 1000.0
    assert s.base_unit == "g"
    assert s.kind == "mass"
    assert s.source == "structured"
    assert s.flag is None


def test_unit_cell_has_matching_embedded_number_no_double_multiply():
    cfg = _cfg()
    unit_key, emb, flag = parse_unit_cell("250gm", cfg)
    assert unit_key == "gm"
    assert emb == 250.0
    assert flag == "UNIT_CELL_HAS_NUMBER"

    s = resolve_size("Capsicum", 250, "250gm", cfg)
    assert s.base_qty == 250.0
    assert s.base_unit == "g"
    assert s.flag == "UNIT_CELL_HAS_NUMBER"


def test_unit_cell_has_conflicting_embedded_number():
    cfg = _cfg()
    s = resolve_size("Capsicum", 250, "500gm", cfg)
    assert s.base_qty is None
    assert s.flag == "SIZE_CONFLICT"


def test_name_and_structured_conflict_flags_size_conflict():
    cfg = _cfg()
    s = resolve_size("Tomato 1kg", 500, "gm", cfg)
    assert s.base_qty is None
    assert s.flag == "SIZE_CONFLICT"


def test_extract_quantity_multipack_fraction_pack_of_and_multi_qty():
    cfg = _cfg()

    s1, spans1 = extract_quantity("Eggs 6x45g", cfg)
    assert s1 is not None
    assert s1.base_qty == 270.0
    assert s1.base_unit == "g"
    assert len(spans1) == 1

    s2, _ = extract_quantity("Rice 1/2 kg", cfg)
    assert s2 is not None
    assert s2.base_qty == 500.0
    assert s2.base_unit == "g"

    s3, _ = extract_quantity("Eggs pack of 12", cfg)
    assert s3 is not None
    assert s3.base_qty == 12.0
    assert s3.base_unit == "pcs"
    assert s3.kind == "count"

    s4, _ = extract_quantity("Pack 500g or 1kg", cfg)
    assert s4 is not None
    assert s4.base_qty is None
    assert s4.flag == "MULTI_QTY"


def test_punnet_and_bundle_units():
    cfg = _cfg()
    s_punnet = resolve_size("Strawberry", 1, "Punnet", cfg)
    assert s_punnet.base_qty == 1.0
    assert s_punnet.base_unit == "punnet"
    assert s_punnet.kind == "count"

    s_bundle = resolve_size("Palak", 1, "Bundle", cfg)
    assert s_bundle.base_qty == 1.0
    assert s_bundle.base_unit == "bundle"
    assert s_bundle.kind == "count"


def test_unknown_unit_flagged():
    cfg = _cfg()
    unit_key, emb, flag = parse_unit_cell("carton", cfg)
    assert unit_key is None
    assert emb is None
    assert flag == "UNKNOWN_UNIT"

    s = resolve_size("Apples", 1, "carton", cfg)
    assert s.base_qty is None
    assert s.flag == "UNKNOWN_UNIT"


def test_parse_unit_cell_zero_embedded_number_rejected():
    cfg = _cfg()
    unit_key, emb, flag = parse_unit_cell("0gm", cfg)
    assert unit_key is None
    assert emb is None
    assert flag == "UNKNOWN_UNIT"


def test_resolve_size_name_only_fallback_when_structured_blank():
    cfg = _cfg()
    s = resolve_size("Organic Tomato 500g", None, "", cfg)
    assert s.base_qty == 500.0
    assert s.base_unit == "g"
    assert s.kind == "mass"
    assert s.source == "name"
    assert s.flag is None


def test_add_attributes_farmer_pack_math_integral_and_fractional():
    cfg = _cfg()
    df = pd.DataFrame([
        {
            "row_id": 2,
            "name": "Yellow Capsicum",
            "delivered": 2.0,
            "unit": "kg",
            "pack_size": 0.25,
        },
        {
            "row_id": 3,
            "name": "Tomato",
            "delivered": 1.0,
            "unit": "kg",
            "pack_size": 0.4,
        },
    ])
    out = add_attributes(df, "farmer", cfg)

    assert math.isclose(out.iloc[0]["size_base_qty"], 250.0)
    assert out.iloc[0]["size_base_unit"] == "g"
    assert out.iloc[0]["size_kind"] == "mass"
    assert math.isclose(out.iloc[0]["packs"], 8.0)
    assert bool(out.iloc[0]["packs_integral"]) is True

    assert math.isclose(out.iloc[1]["size_base_qty"], 400.0)
    assert math.isclose(out.iloc[1]["packs"], 2.5)
    assert bool(out.iloc[1]["packs_integral"]) is False


def test_build_name_parts_slash_synonyms_and_noise_word():
    cfg = _cfg()
    parts = build_name_parts("Palak / Spinach - Natural", cfg)
    assert parts.core == "palak"
    assert parts.variants == ["palak", "spinach"]
    assert parts.fingerprints == ["palak", "spinach"]
    assert parts.qualifiers == ""
    assert parts.flags == []


def test_build_name_parts_brackets_qualifiers_and_hindi_dropped():
    cfg = _cfg()
    parts1 = build_name_parts("Raw Banana (For Curry) - Natural", cfg)
    assert parts1.core == "raw banana"
    assert parts1.variants == ["raw banana"]
    assert parts1.qualifiers == "for curry"
    assert parts1.flags == []

    parts2 = build_name_parts("Desi Cow Fresh A2 Milk (देसी गाय दूध)", cfg)
    assert parts2.core == "desi cow fresh a2 milk"
    assert parts2.qualifiers == ""
    assert parts2.flags == []


def test_build_name_parts_slash_without_spaces_and_word_order_fingerprint():
    cfg = _cfg()
    parts = build_name_parts("Rose Apple/Panneer - Natural", cfg)
    assert parts.variants == ["rose apple", "panneer"]

    p1 = build_name_parts("Hybrid Tomato 1kg", cfg)
    p2 = build_name_parts("1 Kg Tomato Hybrid", cfg)
    assert p1.fingerprints[0] == "hybrid tomato"
    assert p2.fingerprints[0] == "hybrid tomato"


def test_build_name_parts_non_latin_only_and_empty_flags():
    cfg = _cfg()
    hindi = build_name_parts("देसी टमाटर", cfg)
    assert len(hindi.variants) == 1
    assert hindi.variants[0] != ""
    assert "NON_LATIN_ONLY" in hindi.flags

    empty = build_name_parts("   ", cfg)
    assert empty.core == ""
    assert empty.variants == []
    assert empty.fingerprints == []
    assert "NAME_EMPTY" in empty.flags


def test_add_attributes_products_preserves_variant_label_without_normalizing():
    cfg = _cfg()
    df = pd.DataFrame([
        {
            "row_id": 2,
            "name": "Palak / Spinach - Natural",
            "variant": "आधा किलो",
            "size_qty": 1,
            "size_unit": "Bundle",
        }
    ])
    out = add_attributes(df, "products", cfg)
    assert out.iloc[0]["core"] == "palak"
    assert out.iloc[0]["variants"] == ["palak", "spinach"]
    assert out.iloc[0]["fingerprints"] == ["palak", "spinach"]
    assert out.iloc[0]["qualifiers"] == ""
    assert out.iloc[0]["name_flags"] == []
    assert out.iloc[0]["variant_label"] == "आधा किलो"
