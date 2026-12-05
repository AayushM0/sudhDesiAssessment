from __future__ import annotations

import hashlib
import zipfile
from dataclasses import replace
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

from product_sync.config import Config, load_config
from product_sync.loader import load_sheet, prepare_workbook
from product_sync.models import AlreadyAppliedError, LoadedSheet, VerificationError
from product_sync.updater import apply


REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


@pytest.fixture(scope="module")
def cfg() -> Config:
    return load_config(REPO_CONFIG)


def _make_products_file(
    path: Path,
    rows: list[list[object]],
    *,
    extra_zip_part: str | None = None,
) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Products"
    ws.append(["parent_product_name", "price", "mrp_price", "stock", "quantity", "unit", "notes_formula"])
    for r in rows:
        # r is [name, price, mrp, stock, formula] -> pad quantity & unit
        ws.append([r[0], r[1], r[2], r[3], 1, "pcs", r[4]])
    wb.save(path)
    wb.close()

    if extra_zip_part:
        tmp = path.with_suffix(".tmp.zip")
        with zipfile.ZipFile(path, "r") as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                zout.writestr(item, zin.read(item.filename))
            zout.writestr(extra_zip_part, "<metadata/>")
        tmp.replace(path)
    return path


def _load_products(path: Path, tmp_dir: Path, cfg: Config) -> LoadedSheet:
    prep = prepare_workbook(path, tmp_dir)
    return load_sheet(prep, cfg.files.products_sheet, cfg, "products")


def _decision(f_row: int, p_row: int, status: str = "MATCHED") -> dict[str, object]:
    return {
        "status": status,
        "farmer_row": f_row,
        "product_row": p_row,
        "product_name": "Item",
    }


def test_stock_990_plus_45_packs(tmp_path: Path, cfg: Config):
    p_path = _make_products_file(
        tmp_path / "products.xlsx",
        [["Palak", 30, 35, 990, "=1+1"]],
    )
    p_loaded = _load_products(p_path, tmp_path / "work", cfg)
    farmer = pd.DataFrame([{"row_id": 2, "name": "Palak", "sale_price": 32, "mrp": 38, "delivered": 45, "pack_size": 1}])
    out = tmp_path / "out" / "updated.xlsx"

    res = apply([_decision(2, 2)], farmer, p_loaded, out, cfg)
    wb = openpyxl.load_workbook(res.out_path, data_only=False)
    ws = wb["Products"]
    assert ws.cell(row=2, column=4).value == 1035
    assert isinstance(ws.cell(row=2, column=4).value, int)
    wb.close()


def test_stock_0_plus_8_packs_vs_2_delivered_mode(tmp_path: Path, cfg: Config):
    p_path = _make_products_file(
        tmp_path / "products.xlsx",
        [["Coriander", 20, 25, 0, "=2+2"]],
    )
    farmer = pd.DataFrame([{"row_id": 2, "name": "Coriander", "sale_price": 20, "mrp": 25, "delivered": 2.0, "pack_size": 0.25}])

    # packs mode -> 2.0 / 0.25 = 8
    p_loaded1 = _load_products(p_path, tmp_path / "w1", cfg)
    out1 = tmp_path / "out1" / "updated.xlsx"
    apply([_decision(2, 2)], farmer, p_loaded1, out1, cfg)
    wb1 = openpyxl.load_workbook(out1, data_only=False)
    assert wb1["Products"].cell(row=2, column=4).value == 8
    wb1.close()

    # delivered mode -> 2
    cfg_del = replace(cfg, stock=replace(cfg.stock, stock_mode="delivered"))
    p_loaded2 = _load_products(p_path, tmp_path / "w2", cfg_del)
    out2 = tmp_path / "out2" / "updated.xlsx"
    apply([_decision(2, 2)], farmer, p_loaded2, out2, cfg_del)
    wb2 = openpyxl.load_workbook(out2, data_only=False)
    assert wb2["Products"].cell(row=2, column=4).value == 2
    wb2.close()


def test_stock_2_5_plus_1_25(tmp_path: Path, cfg: Config):
    p_path = _make_products_file(
        tmp_path / "products.xlsx",
        [["Potato", 30, 40, 2.5, "=3+3"]],
    )
    p_loaded = _load_products(p_path, tmp_path / "work", cfg)
    farmer = pd.DataFrame([{"row_id": 2, "name": "Potato", "sale_price": 30, "mrp": 40, "delivered": 1.25, "pack_size": 1}])
    out = tmp_path / "out" / "updated.xlsx"

    apply([_decision(2, 2)], farmer, p_loaded, out, cfg)
    wb = openpyxl.load_workbook(out, data_only=False)
    assert wb["Products"].cell(row=2, column=4).value == pytest.approx(3.75)
    wb.close()


def test_blank_farmer_price_and_negative_farmer_price(tmp_path: Path, cfg: Config):
    p_path = _make_products_file(
        tmp_path / "products.xlsx",
        [["Palak", 30, 35, 10, "=1+1"], ["Tomato", 40, 50, 10, "=1+1"]],
    )
    p_loaded = _load_products(p_path, tmp_path / "work", cfg)
    farmer = pd.DataFrame([
        {"row_id": 2, "name": "Palak", "sale_price": None, "mrp": None, "delivered": 5, "pack_size": 1},
        {"row_id": 3, "name": "Tomato", "sale_price": -10, "mrp": -5, "delivered": 2, "pack_size": 1},
    ])
    out = tmp_path / "out" / "updated.xlsx"
    res = apply([_decision(2, 2), _decision(3, 3)], farmer, p_loaded, out, cfg)

    wb = openpyxl.load_workbook(out, data_only=False)
    ws = wb["Products"]
    assert ws.cell(row=2, column=2).value == 30
    assert ws.cell(row=2, column=3).value == 35
    assert ws.cell(row=3, column=2).value == 40
    assert ws.cell(row=3, column=3).value == 50
    wb.close()

    issue_codes = {(i.row_id, i.issue) for i in res.issues}
    assert (2, "PRICE_BLANK") in issue_codes
    assert (3, "NEGATIVE_PRICE") in issue_codes


def test_blank_delivered_leaves_stock_unchanged(tmp_path: Path, cfg: Config):
    p_path = _make_products_file(
        tmp_path / "products.xlsx",
        [["Palak", 30, 35, 15, "=1+1"]],
    )
    p_loaded = _load_products(p_path, tmp_path / "work", cfg)
    farmer = pd.DataFrame([{"row_id": 2, "name": "Palak", "sale_price": 32, "mrp": 38, "delivered": None, "pack_size": 1}])
    out = tmp_path / "out" / "updated.xlsx"
    apply([_decision(2, 2)], farmer, p_loaded, out, cfg)

    wb = openpyxl.load_workbook(out, data_only=False)
    assert wb["Products"].cell(row=2, column=4).value == 15
    wb.close()


def test_blank_old_stock_treated_as_zero(tmp_path: Path, cfg: Config):
    p_path = _make_products_file(
        tmp_path / "products.xlsx",
        [["Palak", 30, 35, None, "=1+1"]],
    )
    p_loaded = _load_products(p_path, tmp_path / "work", cfg)
    farmer = pd.DataFrame([{"row_id": 2, "name": "Palak", "sale_price": 30, "mrp": 35, "delivered": 4, "pack_size": 1}])
    out = tmp_path / "out" / "updated.xlsx"
    res = apply([_decision(2, 2)], farmer, p_loaded, out, cfg)

    wb = openpyxl.load_workbook(out, data_only=False)
    assert wb["Products"].cell(row=2, column=4).value == 4
    wb.close()
    assert any(i.issue == "STOCK_BLANK_AS_ZERO" for i in res.issues)


def test_target_is_formula_skipped_and_untouched_rows_and_formulas_preserved(tmp_path: Path, cfg: Config):
    p_path = _make_products_file(
        tmp_path / "products.xlsx",
        [
            ["Palak", "=10+20", 35, "=5+5", "=1+1"],
            ["Tomato", 50, 60, 20, "=C2+1"],
            ["Onion", 40, 45, 10, "=D2*2"],
        ],
    )
    p_loaded = _load_products(p_path, tmp_path / "work", cfg)
    farmer = pd.DataFrame([
        {"row_id": 2, "name": "Palak", "sale_price": 32, "mrp": 38, "delivered": 4, "pack_size": 1},
        {"row_id": 3, "name": "Tomato", "sale_price": 55, "mrp": 65, "delivered": 5, "pack_size": 1},
        {"row_id": 4, "name": "Onion", "sale_price": 42, "mrp": 48, "delivered": 3, "pack_size": 1},
    ])
    out = tmp_path / "out" / "updated.xlsx"
    res = apply(
        [_decision(2, 2, "MATCHED"), _decision(3, 3, "AMBIGUOUS"), _decision(4, 4, "UNMATCHED")],
        farmer,
        p_loaded,
        out,
        cfg,
    )

    wb = openpyxl.load_workbook(out, data_only=False)
    ws = wb["Products"]
    # Target formula cells untouched
    assert ws.cell(row=2, column=2).value == "=10+20"
    assert ws.cell(row=2, column=4).value == "=5+5"
    # Non-formula MRP updated
    assert ws.cell(row=2, column=3).value == 38
    # Unmatched & ambiguous rows untouched
    assert ws.cell(row=3, column=2).value == 50
    assert ws.cell(row=4, column=2).value == 40
    # Untouched formula cells still formulas
    assert ws.cell(row=2, column=7).value == "=1+1"
    assert ws.cell(row=3, column=7).value == "=C2+1"
    assert ws.cell(row=4, column=7).value == "=D2*2"
    wb.close()

    assert sum(1 for i in res.issues if i.issue == "TARGET_IS_FORMULA") == 2


def test_xls_named_ooxml_input_produces_valid_xlsx_and_leaves_input_byte_identical(tmp_path: Path, cfg: Config):
    p_path = _make_products_file(
        tmp_path / "products.xls",
        [["Palak", 30, 35, 10, "=1+1"]],
    )
    sha_before = hashlib.sha256(p_path.read_bytes()).hexdigest()
    p_loaded = _load_products(p_path, tmp_path / "work", cfg)
    farmer = pd.DataFrame([{"row_id": 2, "name": "Palak", "sale_price": 32, "mrp": 38, "delivered": 5, "pack_size": 1}])
    out = tmp_path / "out" / "updated_products.xlsx"

    res = apply([_decision(2, 2)], farmer, p_loaded, out, cfg)
    assert res.out_path == out
    assert out.exists()
    assert hashlib.sha256(p_path.read_bytes()).hexdigest() == sha_before
    wb = openpyxl.load_workbook(out, data_only=False)
    assert wb["Products"].cell(row=2, column=4).value == 15
    wb.close()


def test_idempotency_blocks_second_run_unless_force_and_dry_run_reports(tmp_path: Path, cfg: Config):
    p_path = _make_products_file(tmp_path / "products.xlsx", [["Palak", 30, 35, 10, "=1+1"]])
    p_loaded = _load_products(p_path, tmp_path / "work", cfg)
    farmer = pd.DataFrame([{"row_id": 2, "name": "Palak", "sale_price": 32, "mrp": 38, "delivered": 5, "pack_size": 1}])
    out_dir = tmp_path / "out"
    cfg_local = replace(
        cfg,
        paths=replace(cfg.paths, output_dir=str(out_dir)),
        safety=replace(cfg.safety, idempotency_ledger=str(out_dir / "run_log.json")),
    )
    out = out_dir / "updated.xlsx"

    # First run succeeds
    res1 = apply([_decision(2, 2)], farmer, p_loaded, out, cfg_local, farmer_sha256="abc123")
    assert res1.already_applied_would_block is False

    # Second run without force raises AlreadyAppliedError
    with pytest.raises(AlreadyAppliedError):
        apply([_decision(2, 2)], farmer, p_loaded, out, cfg_local, farmer_sha256="abc123")

    # Dry run does not raise, but flags already_applied_would_block
    res_dry = apply([_decision(2, 2)], farmer, p_loaded, out, cfg_local, dry_run=True, farmer_sha256="abc123")
    assert res_dry.already_applied_would_block is True

    # Force proceeds
    res_force = apply([_decision(2, 2)], farmer, p_loaded, out, cfg_local, force=True, farmer_sha256="abc123")
    assert res_force.out_path == out


def test_injected_stray_write_raises_verification_error_with_no_output(tmp_path: Path, cfg: Config, monkeypatch):
    p_path = _make_products_file(tmp_path / "products.xlsx", [["Palak", 30, 35, 10, "=1+1"]])
    p_loaded = _load_products(p_path, tmp_path / "work", cfg)
    farmer = pd.DataFrame([{"row_id": 2, "name": "Palak", "sale_price": 32, "mrp": 38, "delivered": 5, "pack_size": 1}])
    out = tmp_path / "out" / "updated.xlsx"

    orig_cell = openpyxl.worksheet.worksheet.Worksheet.cell

    def _stray_cell(self, row, column, value=None):
        res = orig_cell(self, row, column, value)
        if row == 2 and column == 2 and value is not None:
            orig_cell(self, 2, 7, "STRAY_CORRUPTION")
        return res

    monkeypatch.setattr(openpyxl.worksheet.worksheet.Worksheet, "cell", _stray_cell)

    with pytest.raises(VerificationError):
        apply([_decision(2, 2)], farmer, p_loaded, out, cfg)
    assert not out.exists()


def test_zip_part_diff_reports_preservation_warning(tmp_path: Path, cfg: Config):
    p_path = _make_products_file(
        tmp_path / "products.xlsx",
        [["Palak", 30, 35, 10, "=1+1"]],
        extra_zip_part="xl/metadata.xml",
    )
    p_loaded = _load_products(p_path, tmp_path / "work", cfg)
    farmer = pd.DataFrame([{"row_id": 2, "name": "Palak", "sale_price": 32, "mrp": 38, "delivered": 5, "pack_size": 1}])
    out = tmp_path / "out" / "updated.xlsx"

    res = apply([_decision(2, 2)], farmer, p_loaded, out, cfg)
    assert "xl/metadata.xml" in res.dropped_parts
    assert any("PRESERVATION_WARNING" in w and "xl/metadata.xml" in w for w in res.warnings)


def test_price_jump_and_sale_gt_mrp_warnings(tmp_path: Path, cfg: Config):
    p_path = _make_products_file(
        tmp_path / "products.xlsx",
        [["Palak", 10, 50, 10, "=1+1"]],
    )
    p_loaded = _load_products(p_path, tmp_path / "work", cfg)
    farmer = pd.DataFrame([{"row_id": 2, "name": "Palak", "sale_price": 100, "mrp": 80, "delivered": 1, "pack_size": 1}])
    out = tmp_path / "out" / "updated.xlsx"

    res = apply([_decision(2, 2)], farmer, p_loaded, out, cfg)
    issue_codes = {i.issue for i in res.issues}
    assert "PRICE_JUMP" in issue_codes
    assert "SALE_GT_MRP" in issue_codes
