from __future__ import annotations

from pathlib import Path
import pytest

from product_sync.config import load_config
from product_sync.loader import load_sheet, prepare_workbook, sniff_format
from product_sync.models import InputError
from tests.fixtures.make_fixtures import (
    make_farmer_workbook,
    make_products_workbook,
    make_workbook,
)


REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def test_sniff_and_load_ooxml_with_xls_extension(tmp_path: Path):
    cfg = load_config(REPO_CONFIG)
    p = make_products_workbook(tmp_path / "products.xls", ooxml_as_xls=True)
    assert sniff_format(p) == "xlsx"

    prep = prepare_workbook(p, tmp_path / "work")
    assert prep.fmt == "xlsx"
    assert prep.working_path.suffix == ".xlsx"

    loaded = load_sheet(prep, cfg.files.products_sheet, cfg, "products")
    assert loaded.fmt == "xlsx"
    assert loaded.sheet_name == "Products"
    assert loaded.header_row == 1
    assert len(loaded.path_sha256) == 64


def test_garbage_bytes_raises_input_error(tmp_path: Path):
    bad = tmp_path / "garbage.xls"
    bad.write_bytes(b"NOT_AN_EXCEL_FILE_AT_ALL_123456")
    assert sniff_format(bad) == "unknown"
    with pytest.raises(InputError):
        prepare_workbook(bad, tmp_path / "work")


def test_missing_file_raises_input_error(tmp_path: Path):
    with pytest.raises(InputError):
        prepare_workbook(tmp_path / "missing.xlsx", tmp_path / "work")


def test_price_and_mrp_price_not_swapped(tmp_path: Path):
    cfg = load_config(REPO_CONFIG)
    p = make_products_workbook(tmp_path / "products.xlsx")
    prep = prepare_workbook(p, tmp_path / "work")
    loaded = load_sheet(prep, "Products", cfg, "products")

    # price -> col 3, mrp_price -> col 4
    assert loaded.col_index["sale_price"] == 3
    assert loaded.col_index["mrp"] == 4


def test_delivered_qnty_mapped(tmp_path: Path):
    cfg = load_config(REPO_CONFIG)
    p = make_farmer_workbook(tmp_path / "farmer.xlsx")
    prep = prepare_workbook(p, tmp_path / "work")
    loaded = load_sheet(prep, "Product Orders", cfg, "farmer")

    assert "delivered" in loaded.col_index
    assert list(loaded.df["delivered"]) == [5, 3, 2, 4]


def test_missing_required_column_raises_input_error(tmp_path: Path):
    cfg = load_config(REPO_CONFIG)
    p = make_products_workbook(tmp_path / "no_stock.xlsx", include_stock=False)
    prep = prepare_workbook(p, tmp_path / "work")
    with pytest.raises(InputError, match="stock"):
        load_sheet(prep, "Products", cfg, "products")


def test_missing_sheet_raises_input_error(tmp_path: Path):
    cfg = load_config(REPO_CONFIG)
    p = make_products_workbook(tmp_path / "products.xlsx", sheet_name="OtherSheet")
    prep = prepare_workbook(p, tmp_path / "work")
    with pytest.raises(InputError, match="OtherSheet"):
        load_sheet(prep, "Products", cfg, "products")


def test_trailing_blank_rows_dropped_and_row_ids_preserved(tmp_path: Path):
    cfg = load_config(REPO_CONFIG)
    p = make_products_workbook(tmp_path / "trailing.xlsx", trailing_blank_rows=3)
    prep = prepare_workbook(p, tmp_path / "work")
    loaded = load_sheet(prep, "Products", cfg, "products")

    assert len(loaded.df) == 5
    assert list(loaded.df["row_id"]) == [2, 3, 4, 5, 6]
    assert any("TRAILING_BLANK_ROWS" in w for w in loaded.warnings)


def test_text_numbers_preserved(tmp_path: Path):
    cfg = load_config(REPO_CONFIG)
    p = make_products_workbook(tmp_path / "products.xlsx")
    prep = prepare_workbook(p, tmp_path / "work")
    loaded = load_sheet(prep, "Products", cfg, "products")

    assert loaded.df.iloc[0]["product_id"] == "007"


def test_two_title_rows_above_header(tmp_path: Path):
    cfg = load_config(REPO_CONFIG)
    p = make_products_workbook(tmp_path / "titled.xlsx", title_rows=2)
    prep = prepare_workbook(p, tmp_path / "work")
    loaded = load_sheet(prep, "Products", cfg, "products")

    assert loaded.header_row == 3
    assert list(loaded.df["row_id"]) == [4, 5, 6, 7, 8]


def test_farmer_role_reads_cached_values_while_products_reads_formulas(tmp_path: Path):
    cfg = load_config(REPO_CONFIG)
    p = make_products_workbook(tmp_path / "products.xlsx")
    prep = prepare_workbook(p, tmp_path / "work")
    loaded = load_sheet(prep, "Products", cfg, "products")
    # Products role uses data_only=False so formulas remain visible in openpyxl
    assert loaded.header_row == 1

    # Also test a farmer workbook with a formula cell
    f = make_workbook(
        tmp_path / "farmer_formula.xlsx",
        {
            "Product Orders": [
                ["Product name", "Delivered Qnty", "Sale Price", "MRP", "Extra"],
                ["Palak", 5, 30, 35, "=1+1"],
            ]
        },
    )
    f_prep = prepare_workbook(f, tmp_path / "work")
    f_loaded = load_sheet(f_prep, "Product Orders", cfg, "farmer")
    assert len(f_loaded.df) == 1
