from __future__ import annotations

import csv
import os
import subprocess
import sys
from pathlib import Path

import openpyxl
import pandas as pd
import pytest
import yaml

from product_sync.models import EXIT_ALREADY_APPLIED, EXIT_OK
from tests.fixtures.make_fixtures import make_workbook


REPO_ROOT = Path(__file__).resolve().parents[1]
REPO_CONFIG = REPO_ROOT / "config.yaml"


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


def _write_cfg(tmp_path: Path, aliases_path: Path, out_dir: Path) -> Path:
    data = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    data["paths"] = {
        "aliases": str(aliases_path),
        "work_dir": str(tmp_path / "work"),
        "output_dir": str(out_dir),
    }
    data["safety"]["idempotency_ledger"] = str(out_dir / ".applied.json")
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return cfg_path


def test_e2e_25_plus_rows_all_tiers_learn_preservation_and_idempotency(tmp_path: Path):
    products_path = tmp_path / "products.xls"
    farmer_path = tmp_path / "farmer.xls"
    aliases_path = tmp_path / "aliases.csv"
    out_dir = tmp_path / "out"
    cfg_path = _write_cfg(tmp_path, aliases_path, out_dir)

    aliases_path.write_text("farmer_name,product_name\nBhindi,Okra\n", encoding="utf-8")

    # 25+ product rows (plus title row)
    p_rows = [
        ["Catalogue Export"],
        [
            "parent_product_name", "child_product_name", "price", "mrp_price",
            "stock", "quantity", "unit", "item_code", "product_id", "Category", "formula_col",
        ],
        # row 3: exact match
        ["Carrot", "Carrot 500g", 30, 35, 10, 500, "gm", "IC01", "P01", "Vegetables", "=C3+1"],
        # row 4: word order swap
        ["Apple Green", "Green Apple 1kg", 100, 120, 5, 1, "kg", "IC02", "P02", "Fruits", "=C4+1"],
        # row 5: case + noise
        ["Palak - Natural", "Palak 1 Bundle", 25, 30, 990, 1, "Bundle", "IC03", "P03", "Vegetables", "=C5+1"],
        # row 6: 1kg vs 1000g
        ["Onion", "Onion 1000g", 40, 45, 20, 1000, "g", "IC04", "P04", "Vegetables", "=C6+1"],
        # row 7: minor typo
        ["Potato", "Potato 1kg", 30, 35, 15, 1, "kg", "IC05", "P05", "Vegetables", "=C7+1"],
        # row 8: 500g vs only 1kg (size mismatch)
        ["Rose Apple", "Rose Apple 1kg", 80, 90, 8, 1, "kg", "IC06", "P06", "Fruits", "=C8+1"],
        # row 9: subset / ambiguous name
        ["Tomato Hybrid", "Tomato Hybrid 1kg", 45, 50, 12, 1, "kg", "IC07", "P07", "Vegetables", "=C9+1"],
        # row 10: contested SKU
        ["Cucumber", "Cucumber 500g", 20, 25, 7, 500, "g", "IC08", "P08", "Vegetables", "=C10+1"],
        # rows 11-12: duplicate catalogue SKUs
        ["Dup Item", "Dup A", 10, 12, 5, 1, "pcs", "IC09", "P09", "Vegetables", "=C11+1"],
        ["Dup Item", "Dup B", 12, 15, 6, 1, "pcs", "IC10", "P10", "Vegetables", "=C12+1"],
        # row 13: currency & blank delivered
        ["Ginger", "Ginger 250g", 40, 50, 30, 250, "g", "IC11", "P11", "Vegetables", "=C13+1"],
        # row 14: bad price
        ["Garlic", "Garlic 250g", 50, 60, 14, 250, "g", "IC12", "P12", "Vegetables", "=C14+1"],
        # row 15: alias target
        ["Okra", "Okra 500g", 35, 40, 18, 500, "g", "IC13", "P13", "Vegetables", "=C15+1"],
        # row 16: learn target
        ["Brinjal Long", "Brinjal Long 500g", 30, 35, 11, 500, "g", "IC14", "P14", "Vegetables", "=C16+1"],
        # rows 17-27: extra padding catalogue rows
        ["Mango Alphonso", "1kg", 200, 220, 10, 1, "kg", "IC15", "P15", "Fruits", "=C17+1"],
        ["Banana Yelakki", "500g", 60, 70, 10, 500, "g", "IC16", "P16", "Fruits", "=C18+1"],
        ["Capsicum Red", "500g", 90, 100, 10, 500, "g", "IC17", "P17", "Vegetables", "=C19+1"],
        ["Capsicum Green", "500g", 50, 60, 10, 500, "g", "IC18", "P18", "Vegetables", "=C20+1"],
        ["Cabbage", "1 pc", 35, 40, 10, 1, "pc", "IC19", "P19", "Vegetables", "=C21+1"],
        ["Spinach Baby", "250g", 45, 50, 10, 250, "g", "IC20", "P20", "Vegetables", "=C22+1"],
        ["Coriander", "1 Bundle", 15, 20, 10, 1, "Bundle", "IC21", "P21", "Vegetables", "=C23+1"],
        ["Radish White", "500g", 25, 30, 10, 500, "g", "IC22", "P22", "Vegetables", "=C24+1"],
        ["Sweet Corn", "2 pcs", 40, 45, 10, 2, "pcs", "IC23", "P23", "Vegetables", "=C25+1"],
        ["Lemon", "250g", 30, 35, 10, 250, "g", "IC24", "P24", "Vegetables", "=C26+1"],
        ["Chilli Green", "250g", 25, 30, 10, 250, "g", "IC25", "P25", "Vegetables", "=C27+1"],
    ]
    make_workbook(products_path, {"Products": p_rows, "OtherSheet": [["keep", "=1+1"]]}, ooxml_as_xls=True)

    # 25+ farmer rows
    f_rows = [
        ["Farmer Extract"],
        ["Product name", "Product Category", "Delivered Qnty", "Unit", "Pack Size", "Sale Price", "MRP"],
        ["Carrot", "Vegetables", 2, "kg", 0.5, 32, 36],            # row 3: exact (4 packs)
        ["Green Apple", "Fruits", 3, "kg", 1, 105, 125],            # row 4: word order swap
        ["PALAK", "Vegetables", 45, "Bundle", 1, 29, 30],           # row 5: case + noise
        ["Onion", "Vegetables", 5, "kg", 1, 42, 48],                # row 6: 1kg vs 1000g
        ["Potatoe", "Vegetables", 4, "kg", 1, 31, 36],              # row 7: minor typo
        ["Rose Apple", "Fruits", 2, "kg", 0.5, 85, 95],             # row 8: size mismatch (500g vs 1kg)
        ["Tomato", "Vegetables", 3, "kg", 1, 46, 52],               # row 9: subset name -> AMBIGUOUS/UNMATCHED
        ["Cucumber", "Vegetables", 2, "kg", 0.5, 22, 26],           # row 10: contested SKU #1
        ["Cucumber", "Vegetables", 1, "kg", 0.5, 22, 26],           # row 11: contested SKU #2 (dup farmer)
        ["Dup Item", "Vegetables", 2, "pcs", 1, 11, 13],            # row 12: duplicate catalogue SKUs
        ["Ginger", "Vegetables", "", "g", 250, "₹ 44.50", ""],      # row 13: currency + blank delivered + blank MRP
        ["Garlic", "Vegetables", 1, "kg", 0.25, "abc", 65],         # row 14: bad sale price
        ["Bhindi", "Vegetables", 2, "kg", 0.5, 38, 42],             # row 15: alias in aliases.csv
        ["Eggplant Purple", "Vegetables", 1.5, "kg", 0.5, 32, 38],  # row 16: absent -> UNMATCHED (or learn)
        ["Dragonfruit", "Fruits", 2, "pcs", 1, 120, 140],           # row 17: absent -> UNMATCHED
        ["Mango Alphonso", "Fruits", 3, "kg", 1, 210, 230],         # row 18
        ["Banana Yelakki", "Fruits", 2, "kg", 0.5, 62, 72],         # row 19
        ["Capsicum Red", "Vegetables", 1.5, "kg", 0.5, 92, 105],    # row 20
        ["Capsicum Green", "Vegetables", 2, "kg", 0.5, 52, 62],     # row 21
        ["Cabbage", "Vegetables", 5, "pc", 1, 36, 42],              # row 22
        ["Spinach Baby", "Vegetables", 1, "kg", 0.25, 48, 55],      # row 23
        ["Coriander", "Vegetables", 10, "Bundle", 1, 16, 22],       # row 24
        ["Radish White", "Vegetables", 2, "kg", 0.5, 26, 32],       # row 25
        ["Sweet Corn", "Vegetables", 4, "pcs", 2, 42, 48],          # row 26
        ["Lemon", "Vegetables", 1, "kg", 0.25, 32, 38],             # row 27
    ]
    make_workbook(farmer_path, {"Product Orders": f_rows}, ooxml_as_xls=True)

    res = _run_cli(
        ["run", "--products", str(products_path), "--farmer", str(farmer_path), "--config", str(cfg_path), "--out", str(out_dir)],
        tmp_path,
    )
    assert res.returncode == EXIT_OK, f"stdout={res.stdout}\nstderr={res.stderr}"

    updated_wb = openpyxl.load_workbook(out_dir / "updated_products.xlsx", data_only=False)
    ws_p = updated_wb["Products"]
    assert ws_p.cell(row=3, column=5).value == 14   # Carrot: 10 + 4 packs
    assert ws_p.cell(row=5, column=5).value == 1035 # Palak: 990 + 45
    assert ws_p.cell(row=13, column=5).value == 30  # Ginger: blank delivered -> unchanged
    assert ws_p.cell(row=13, column=3).value == 44.5 # Ginger: currency parsed
    assert ws_p.cell(row=13, column=4).value == 50   # Ginger: blank MRP -> kept old
    assert ws_p.cell(row=15, column=5).value == 22  # Okra (via Bhindi alias): 18 + 4 packs
    assert ws_p.cell(row=3, column=11).value == "=C3+1" # formula preserved
    assert updated_wb["OtherSheet"].cell(row=1, column=2).value == "=1+1"
    updated_wb.close()

    # Rerun with same farmer file -> exit code 4
    res_rerun = _run_cli(
        ["run", "--products", str(products_path), "--farmer", str(farmer_path), "--config", str(cfg_path), "--out", str(out_dir)],
        tmp_path,
    )
    assert res_rerun.returncode == EXIT_ALREADY_APPLIED

    # Test `learn` round-trip on Ambiguous sheet
    report_path = out_dir / "report.xlsx"
    rep_wb = openpyxl.load_workbook(report_path)
    ws_amb = rep_wb["Ambiguous"]
    headers = [ws_amb.cell(row=1, column=c).value for c in range(1, ws_amb.max_column + 1)]
    choice_col = headers.index("Reviewer choice (product row)") + 1
    alt1_row_col = headers.index("alt1_row") + 1
    alt1_name_col = headers.index("alt1_name") + 1
    fname_col = headers.index("farmer_name") + 1

    # Pick first ambiguous row that has a non-empty alt1_row
    chosen_pair = None
    for r in range(2, ws_amb.max_row + 1):
        alt_r = ws_amb.cell(row=r, column=alt1_row_col).value
        alt_n = ws_amb.cell(row=r, column=alt1_name_col).value
        f_n = ws_amb.cell(row=r, column=fname_col).value
        if alt_r not in (None, ""):
            ws_amb.cell(row=r, column=choice_col, value=alt_r)
            chosen_pair = (str(f_n).strip(), str(alt_n).strip())
            break
    assert chosen_pair is not None
    rep_wb.save(report_path)
    rep_wb.close()

    res_learn = _run_cli(
        ["learn", "--report", str(report_path), "--aliases", str(aliases_path)],
        tmp_path,
    )
    assert res_learn.returncode == EXIT_OK, f"stdout={res_learn.stdout}\nstderr={res_learn.stderr}"
    assert "Added 1" in res_learn.stdout

    # Running learn again deduplicates
    res_learn2 = _run_cli(
        ["learn", "--report", str(report_path), "--aliases", str(aliases_path)],
        tmp_path,
    )
    assert res_learn2.returncode == EXIT_OK
    assert "Added 0" in res_learn2.stdout

    with aliases_path.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 2
    assert any(r["farmer_name"] == chosen_pair[0] and r["product_name"] == chosen_pair[1] for r in rows)
