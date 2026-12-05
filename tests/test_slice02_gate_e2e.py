from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import openpyxl
import pandas as pd
import yaml

from tests.fixtures.make_fixtures import make_workbook


REPO_ROOT = Path(__file__).resolve().parents[1]
REPO_CONFIG = REPO_ROOT / "config.yaml"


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


def _make_gate_workbooks(tmp_path: Path) -> tuple[Path, Path]:
    products = make_workbook(
        tmp_path / "products.xlsx",
        {
            "Products": [
                [
                    "parent_product_name",
                    "child_product_name",
                    "price",
                    "mrp_price",
                    "stock",
                    "quantity",
                    "unit",
                    "item_code",
                    "product_id",
                    "Category",
                ],
                ["Yellow Capsicum", "Yellow Capsicum 250g", 80, 95, 10, 250, "gm", "IC1", "P1", "Veg"],
                ["Yellow Capsicum", "Yellow Capsicum 500g", 150, 180, 20, 500, "gm", "IC2", "P2", "Veg"],
                ["Rose Apple", "Rose Apple 500g", 100, 120, 5, 500, "gm", "IC3", "P3", "Fruit"],
                ["Rose Apple", "Rose Apple 1kg", 190, 220, 7, 1, "kg", "IC4", "P4", "Fruit"],
                ["Papaya", "Papaya 1pc", 60, 70, 12, 1, "Piece", "IC5", "P5", "Fruit"],
            ]
        },
    )
    farmer = make_workbook(
        tmp_path / "farmer.xlsx",
        {
            "Product Orders": [
                [
                    "Product name",
                    "Product Category",
                    "Delivered Qnty",
                    "Unit",
                    "Pack Size",
                    "Sale Price",
                    "MRP",
                ],
                ["Yellow Capsicum", "Veg", 2, "kg", 0.25, 85, 100],
                ["Rose Apple", "Fruit", 1, "kg", 0.25, 90, 110],
                ["Papaya", "Fruit", 3, "kg", 1, 65, 75],
            ]
        },
    )
    return products, farmer


def test_slice02_gate_and_pack_math_packs_mode(tmp_path: Path):
    products, farmer = _make_gate_workbooks(tmp_path)
    out_dir = tmp_path / "out_packs"

    res = _run_cli([
        "run",
        "--products", str(products),
        "--farmer", str(farmer),
        "--config", str(REPO_CONFIG),
        "--out", str(out_dir),
    ])
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"

    wb = openpyxl.load_workbook(out_dir / "updated_products.xlsx", data_only=False)
    ws = wb["Products"]
    # Yellow Capsicum 250gm (row 2): matched, 2kg / 0.25kg = 8 packs -> stock 10 + 8 = 18
    assert ws.cell(row=2, column=3).value == 85
    assert ws.cell(row=2, column=4).value == 100
    assert ws.cell(row=2, column=5).value == 18

    # Yellow Capsicum 500gm (row 3): rejected by size gate -> untouched
    assert ws.cell(row=3, column=3).value == 150
    assert ws.cell(row=3, column=5).value == 20

    # Rose Apple 500gm & 1kg (rows 4, 5): both rejected -> untouched
    assert ws.cell(row=4, column=5).value == 5
    assert ws.cell(row=5, column=5).value == 7

    # Papaya 1pc (row 6): UNIT_KIND_SOFT -> AMBIGUOUS -> untouched
    assert ws.cell(row=6, column=3).value == 60
    assert ws.cell(row=6, column=5).value == 12
    wb.close()

    rwb = openpyxl.load_workbook(out_dir / "report.xlsx")
    amb = list(rwb["Ambiguous"].iter_rows(min_row=2, values_only=True))
    assert len(amb) == 1
    assert amb[0][1] == "Papaya"
    assert "UNIT_KIND_SOFT" in str(amb[0][3])

    unm = list(rwb["Unmatched"].iter_rows(min_row=2, values_only=True))
    assert len(unm) == 1
    assert unm[0][1] == "Rose Apple"
    assert "SIZE_MISMATCH" in str(unm[0][3])
    rwb.close()


def test_slice02_delivered_stock_mode_adds_delivered_qty(tmp_path: Path):
    products, farmer = _make_gate_workbooks(tmp_path)
    cfg_raw = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    cfg_raw["stock"]["stock_mode"] = "delivered"
    cfg_path = tmp_path / "config_delivered.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg_raw), encoding="utf-8")

    out_dir = tmp_path / "out_delivered"
    res = _run_cli([
        "run",
        "--products", str(products),
        "--farmer", str(farmer),
        "--config", str(cfg_path),
        "--out", str(out_dir),
    ])
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"

    wb = openpyxl.load_workbook(out_dir / "updated_products.xlsx", data_only=False)
    ws = wb["Products"]
    # Yellow Capsicum 250gm (row 2): delivered=2 -> stock 10 + 2 = 12
    assert ws.cell(row=2, column=5).value == 12
    wb.close()
