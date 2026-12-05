from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import openpyxl
import pandas as pd

from tests.fixtures.make_fixtures import make_farmer_workbook, make_products_workbook


REPO_ROOT = Path(__file__).resolve().parents[1]
REPO_CONFIG = REPO_ROOT / "config.yaml"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    src_dir = str(REPO_ROOT / "src")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_dir
    return subprocess.run(
        [sys.executable, "-m", "product_sync", *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )


def test_cli_check_succeeds_and_writes_nothing(tmp_path: Path):
    products = make_products_workbook(tmp_path / "products.xls", ooxml_as_xls=True)
    farmer = make_farmer_workbook(tmp_path / "farmer.xls", ooxml_as_xls=True)

    res = _run_cli([
        "check",
        "--products", str(products),
        "--farmer", str(farmer),
        "--config", str(REPO_CONFIG),
    ])
    assert res.returncode == 0, res.stderr
    assert "xlsx" in res.stdout.lower()
    assert "Products" in res.stdout
    assert "Product Orders" in res.stdout


def test_cli_run_end_to_end_exact_match_and_preservation(tmp_path: Path):
    products = make_products_workbook(
        tmp_path / "products.xls",
        trailing_blank_rows=2,
        ooxml_as_xls=True,
    )
    farmer = make_farmer_workbook(tmp_path / "farmer.xls", ooxml_as_xls=True)
    out_dir = tmp_path / "out"

    products_sha_before = _sha256(products)
    farmer_sha_before = _sha256(farmer)

    res = _run_cli([
        "run",
        "--products", str(products),
        "--farmer", str(farmer),
        "--config", str(REPO_CONFIG),
        "--out", str(out_dir),
    ])
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"

    # Input files untouched
    assert _sha256(products) == products_sha_before
    assert _sha256(farmer) == farmer_sha_before

    updated_path = out_dir / "updated_products.xlsx"
    report_path = out_dir / "report.xlsx"
    changelog_path = out_dir / "change_log.csv"

    assert updated_path.exists()
    assert report_path.exists()
    assert changelog_path.exists()

    # Check updated_products.xlsx
    wb = openpyxl.load_workbook(updated_path, data_only=False)
    ws = wb["Products"]
    # Row 2: Palak (matched: price=32, mrp=38, stock=100+5=105)
    assert ws.cell(row=2, column=3).value == 32
    assert ws.cell(row=2, column=4).value == 38
    assert ws.cell(row=2, column=5).value == 105
    # Untouched formula cell in col 11 ("notes_formula")
    assert ws.cell(row=2, column=11).value == "=1+1"

    # Row 3: Raw Banana (matched: price=45, mrp=55, stock=10+3=13)
    assert ws.cell(row=3, column=3).value == 45
    assert ws.cell(row=3, column=4).value == 55
    assert ws.cell(row=3, column=5).value == 13
    assert ws.cell(row=3, column=11).value == "=C2+1"

    # Row 4: Tomato (unmatched -> untouched)
    assert ws.cell(row=4, column=3).value == 50
    assert ws.cell(row=4, column=4).value == 60
    assert ws.cell(row=4, column=5).value == 20
    assert ws.cell(row=4, column=11).value == "=10*2"

    # Row 5 & 6: Dup Item (ambiguous -> untouched)
    assert ws.cell(row=5, column=3).value == 10
    assert ws.cell(row=6, column=3).value == 12

    # Check report.xlsx has 5 sheets in order with frozen A2 and autofilter
    rwb = openpyxl.load_workbook(report_path)
    assert rwb.sheetnames == ["Summary", "Updated", "Ambiguous", "Unmatched", "Data Issues"]
    for name in rwb.sheetnames:
        rws = rwb[name]
        assert rws.freeze_panes == "A2"
        assert rws.auto_filter.ref is not None

    # Check change_log.csv
    cl = pd.read_csv(changelog_path)
    assert len(cl) == 2


def test_cli_run_dry_run_skips_writing_updated_workbook(tmp_path: Path):
    products = make_products_workbook(tmp_path / "products.xlsx")
    farmer = make_farmer_workbook(tmp_path / "farmer.xlsx")
    out_dir = tmp_path / "out_dry"

    res = _run_cli([
        "run",
        "--products", str(products),
        "--farmer", str(farmer),
        "--config", str(REPO_CONFIG),
        "--out", str(out_dir),
        "--dry-run",
    ])
    assert res.returncode == 0, res.stderr
    assert not (out_dir / "updated_products.xlsx").exists()
    assert (out_dir / "report.xlsx").exists()


def test_cli_exit_codes_for_errors(tmp_path: Path):
    products = make_products_workbook(tmp_path / "products.xlsx")
    farmer = make_farmer_workbook(tmp_path / "farmer.xlsx")

    # Missing config -> exit 2
    res_cfg = _run_cli([
        "check",
        "--products", str(products),
        "--farmer", str(farmer),
        "--config", str(tmp_path / "missing.yaml"),
    ])
    assert res_cfg.returncode == 2

    # Missing input -> exit 3
    res_inp = _run_cli([
        "check",
        "--products", str(tmp_path / "missing.xlsx"),
        "--farmer", str(farmer),
        "--config", str(REPO_CONFIG),
    ])
    assert res_inp.returncode == 3
