from __future__ import annotations

import csv
import os
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

from product_sync.models import EXIT_ALREADY_APPLIED, EXIT_OK


REPO_ROOT = Path(__file__).resolve().parents[1]
REPO_CONFIG = REPO_ROOT / "config.yaml"
PRODUCTS_XLS = REPO_ROOT / "Product Details XL.xls"
FARMER_XLS = REPO_ROOT / "Farmer Extract XL.xls"
GOLDEN_CSV = REPO_ROOT / "tests" / "golden" / "expected_9_rows.csv"

pytestmark = [
    pytest.mark.real,
    pytest.mark.skipif(
        not (PRODUCTS_XLS.is_file() and FARMER_XLS.is_file()),
        reason="Real assignment .xls files not present",
    ),
]


def _run_cli(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    return subprocess.run(
        [sys.executable, "-m", "product_sync", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _write_cfg(tmp_path: Path, out_dir: Path, stock_mode: str = "packs") -> Path:
    data = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    data["stock"]["stock_mode"] = stock_mode
    data["paths"] = {
        "aliases": str(tmp_path / "aliases.csv"),
        "work_dir": str(tmp_path / "work"),
        "output_dir": str(out_dir),
    }
    data["safety"]["idempotency_ledger"] = str(out_dir / ".applied.json")
    cfg_path = tmp_path / "config.yaml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return cfg_path


def test_golden_9_rows_packs_and_delivered_modes(tmp_path: Path):
    out_packs = tmp_path / "out_packs"
    cfg_packs = _write_cfg(tmp_path / "p", out_packs, stock_mode="packs")

    res = _run_cli(
        ["run", "--products", str(PRODUCTS_XLS), "--farmer", str(FARMER_XLS), "--config", str(cfg_packs), "--out", str(out_packs)],
        tmp_path,
    )
    assert res.returncode == EXIT_OK, f"stdout={res.stdout}\nstderr={res.stderr}"

    rep_wb = openpyxl.load_workbook(out_packs / "report.xlsx")
    summary = {
        ws_row[0]: ws_row[1]
        for ws_row in rep_wb["Summary"].iter_rows(min_row=2, values_only=True)
        if ws_row[0] is not None
    }
    assert int(summary["matched"]) == 3
    assert int(summary["ambiguous"]) == 1
    assert int(summary["unmatched"]) == 5
    assert "PRESERVATION_WARNING" in summary
    assert "xl/metadata" in str(summary["PRESERVATION_WARNING"])

    # Verify against expected_9_rows.csv
    with GOLDEN_CSV.open("r", encoding="utf-8", newline="") as fh:
        expected = list(csv.DictReader(fh))

    upd_rows = {
        int(r[0]): r
        for r in rep_wb["Updated"].iter_rows(min_row=2, values_only=True)
        if r[0] is not None
    }
    amb_rows = {
        int(r[0]): r
        for r in rep_wb["Ambiguous"].iter_rows(min_row=2, values_only=True)
        if r[0] is not None
    }
    unm_rows = {
        int(r[0]): r
        for r in rep_wb["Unmatched"].iter_rows(min_row=2, values_only=True)
        if r[0] is not None
    }

    for exp in expected:
        f_row = int(exp["farmer_row"])
        status = exp["expected_status"]
        if status == "MATCHED":
            assert f_row in upd_rows
            assert int(upd_rows[f_row][1]) == int(exp["expected_product_row"])
        elif status == "AMBIGUOUS":
            assert f_row in amb_rows
            assert exp["expected_reason"] in str(amb_rows[f_row][3])
        else:
            assert f_row in unm_rows
            assert exp["expected_reason"] in str(unm_rows[f_row][3])

    # Verify Data Issues: rows 520 & 776 CATALOGUE_SALE_GT_MRP, 3 trailing blank rows
    issues = [
        (r[1], r[2], r[5])
        for r in rep_wb["Data Issues"].iter_rows(min_row=2, values_only=True)
        if r[0] is not None
    ]
    # Note: row 795 is flagged in attributes; rows 520 & 776 in cleaner; trailing blank rows in cleaner
    assert any(file == "products" and row_id == 520 and "CATALOGUE_SALE_GT_MRP" in str(msg) for file, row_id, msg in issues)
    assert any(file == "products" and row_id == 776 and "CATALOGUE_SALE_GT_MRP" in str(msg) for file, row_id, msg in issues)
    assert any("TRAILING_BLANK_ROWS" in str(msg) and "3" in str(msg) for _, _, msg in issues)
    rep_wb.close()

    # Verify row 795 (unit="250gm") resolves to 250g with UNIT_CELL_HAS_NUMBER
    from product_sync.attributes import resolve_size
    from product_sync.config import load_config as _load_cfg

    _cfg = _load_cfg(REPO_CONFIG)
    _sz795 = resolve_size("Buffalo Milk Paneer -Traditional ", 250, "250gm", _cfg)
    assert _sz795.base_qty == pytest.approx(250.0)
    assert _sz795.base_unit == "g"
    assert _sz795.flag == "UNIT_CELL_HAS_NUMBER"

    # Check updated_products.xlsx stock values in packs mode
    upd_wb = openpyxl.load_workbook(out_packs / "updated_products.xlsx", data_only=False)
    ws = upd_wb["Products"]
    headers = {ws.cell(row=1, column=c).value: c for c in range(1, ws.max_column + 1)}
    stock_col = headers["stock"]
    assert ws.cell(row=89, column=stock_col).value == 1035   # Palak: 990 + 45
    assert ws.cell(row=517, column=stock_col).value == 8     # Yellow Capsicum: 0 + 8 packs
    assert ws.cell(row=527, column=stock_col).value == 5     # Raw Banana: 1 + 4
    upd_wb.close()

    # Second run with same farmer file -> exit code 4
    res_rerun = _run_cli(
        ["run", "--products", str(PRODUCTS_XLS), "--farmer", str(FARMER_XLS), "--config", str(cfg_packs), "--out", str(out_packs)],
        tmp_path,
    )
    assert res_rerun.returncode == EXIT_ALREADY_APPLIED

    # Delivered mode: Yellow Capsicum stock 0 -> 2
    out_deliv = tmp_path / "out_deliv"
    cfg_deliv = _write_cfg(tmp_path / "d", out_deliv, stock_mode="delivered")
    res_deliv = _run_cli(
        ["run", "--products", str(PRODUCTS_XLS), "--farmer", str(FARMER_XLS), "--config", str(cfg_deliv), "--out", str(out_deliv)],
        tmp_path,
    )
    assert res_deliv.returncode == EXIT_OK
    upd_deliv = openpyxl.load_workbook(out_deliv / "updated_products.xlsx", data_only=False)
    assert upd_deliv["Products"].cell(row=517, column=stock_col).value == 2
    upd_deliv.close()
