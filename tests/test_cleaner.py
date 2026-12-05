from __future__ import annotations

import datetime
import math
from pathlib import Path

import pandas as pd
import pytest

from product_sync.cleaner import clean, parse_number
from product_sync.config import Config, load_config
from product_sync.models import LoadedSheet


REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


@pytest.fixture(scope="module")
def cfg() -> Config:
    return load_config(REPO_CONFIG)


def _make_loaded(df: pd.DataFrame, sheet_name: str = "Sheet1") -> LoadedSheet:
    return LoadedSheet(
        df=df,
        header_row=1,
        col_index={},
        sheet_name=sheet_name,
        path_sha256="deadbeef",
        working_path=Path("dummy.xlsx"),
        fmt="xlsx",
        warnings=[],
    )


@pytest.mark.parametrize(
    "raw, expected_val, expected_flag",
    [
        ("₹ 1,234.50", 1234.5, None),
        ("1,23,456", 123456.0, None),
        ("-1,234.50", -1234.5, None),
        ("+1,234.50", 1234.5, None),
        ("12,5", 12.5, "DECIMAL_COMMA_ASSUMED"),
        ("-12,5", -12.5, "DECIMAL_COMMA_ASSUMED"),
        ("NA", None, "BLANK"),
        ("  ", None, "BLANK"),
        (None, None, "BLANK"),
        (float("nan"), None, "INVALID"),
        (float("inf"), None, "INVALID"),
        ("abc", None, "NOT_NUMERIC"),
        (True, None, "WRONG_TYPE"),
        (datetime.date(2026, 1, 1), None, "WRONG_TYPE"),
        ("  45 ", 45.0, None),
        ("Rs.\u00a0250", 250.0, None),
    ],
)
def test_parse_number_table(cfg: Config, raw, expected_val, expected_flag):
    val, flag = parse_number(raw, cfg)
    if expected_val is None:
        assert val is None
    else:
        assert val == pytest.approx(expected_val)
    assert flag == expected_flag


def test_clean_farmer_prices_and_delivered_policies(cfg: Config):
    df = pd.DataFrame(
        [
            {"row_id": 2, "name": "Palak", "sale_price": -3, "mrp": 0, "delivered": None, "pack_size": ""},
            {"row_id": 3, "name": "Tomato", "sale_price": 60, "mrp": 50, "delivered": -5, "pack_size": 1},
            {"row_id": 4, "name": "   ", "sale_price": 10, "mrp": 20, "delivered": "abc", "pack_size": "xyz"},
        ]
    )
    cleaned, issues = clean(_make_loaded(df), "farmer", cfg)

    # Row 2: negative sale_price -> None + NEGATIVE_PRICE; mrp=0 -> 0.0 + ZERO_PRICE;
    # blank delivered -> 0.0; blank pack_size -> None + PACK_SIZE_MISSING
    assert cleaned.loc[0, "sale_price"] is None
    assert cleaned.loc[0, "mrp"] == 0.0
    assert cleaned.loc[0, "delivered"] == 0.0
    assert cleaned.loc[0, "pack_size"] is None

    # Row 3: sale_price > mrp -> SALE_GT_MRP; negative delivered -> 0.0 + NEGATIVE_DELIVERED
    assert cleaned.loc[1, "sale_price"] == 60.0
    assert cleaned.loc[1, "mrp"] == 50.0
    assert cleaned.loc[1, "delivered"] == 0.0

    # Row 4: blank name -> name_excluded=True + NAME_BLANK; invalid delivered -> 0.0; invalid pack_size -> None
    assert bool(cleaned.loc[2, "name_excluded"]) is True
    assert cleaned.loc[2, "delivered"] == 0.0
    assert cleaned.loc[2, "pack_size"] is None

    issue_codes = {(i.row_id, i.issue) for i in issues}
    assert (2, "NEGATIVE_PRICE") in issue_codes
    assert (2, "ZERO_PRICE") in issue_codes
    assert (2, "PACK_SIZE_MISSING") in issue_codes
    assert (3, "SALE_GT_MRP") in issue_codes
    assert (3, "NEGATIVE_DELIVERED") in issue_codes
    assert (4, "NAME_BLANK") in issue_codes
    assert (4, "PACK_SIZE_MISSING") in issue_codes


def test_clean_products_stock_size_qty_and_sale_gt_mrp(cfg: Config):
    df = pd.DataFrame(
        [
            {"row_id": 2, "name": "Palak", "sale_price": 45, "mrp": 40, "stock": None, "size_qty": ""},
            {"row_id": 3, "name": "Tomato", "sale_price": 20, "mrp": 30, "stock": "bad", "size_qty": "bad"},
            {"row_id": 4, "name": "Onion", "sale_price": 25, "mrp": 30, "stock": -2, "size_qty": 500},
        ]
    )
    cleaned, issues = clean(_make_loaded(df), "products", cfg)

    assert cleaned.loc[0, "stock"] == 0.0
    assert cleaned.loc[0, "size_qty"] is None
    assert cleaned.loc[1, "stock"] is None
    assert cleaned.loc[1, "size_qty"] is None
    assert cleaned.loc[2, "stock"] == -2.0
    assert cleaned.loc[2, "size_qty"] == 500.0

    issue_map = {(i.row_id, i.issue): i for i in issues}
    assert (2, "STOCK_BLANK_AS_ZERO") in issue_map
    assert (2, "SIZE_QTY_INVALID") in issue_map
    assert (2, "CATALOGUE_SALE_GT_MRP") in issue_map
    assert issue_map[(2, "CATALOGUE_SALE_GT_MRP")].severity == "INFO"
    assert (3, "STOCK_INVALID") in issue_map
    assert (3, "SIZE_QTY_INVALID") in issue_map
    assert (4, "NEGATIVE_STOCK") in issue_map
    assert issue_map[(4, "NEGATIVE_STOCK")].severity == "WARN"
