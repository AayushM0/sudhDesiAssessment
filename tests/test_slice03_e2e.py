from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import openpyxl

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


def test_slice03_end_to_end_tier1_fingerprint_and_gate(tmp_path: Path):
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
                ["Palak / Spinach - Natural", "आधा किलो", 30, 35, 10, 1, "Bundle", "IC1", "P1", "Veg"],
                ["Raw Banana (For Curry) - Natural", "1 Piece", 40, 50, 5, 1, "Piece", "IC2", "P2", "Veg"],
                ["Yellow Capsicum", "Yellow Capsicum 250g", 80, 95, 10, 250, "gm", "IC3", "P3", "Veg"],
                ["Papaya", "Papaya 1pc", 60, 70, 12, 1, "Piece", "IC4", "P4", "Fruit"],
                ["Kanji Traditional Drink (Beetroot)", "250 ml", 90, 100, 8, 250, "ml", "IC5", "P5", "Drinks"],
                ["Rose Apple", "Rose Apple 500g", 100, 120, 5, 500, "gm", "IC6", "P6", "Fruit"],
                ["Rose Apple", "Rose Apple 1kg", 190, 220, 7, 1, "kg", "IC7", "P7", "Fruit"],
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
                ["Palak", "Veg", 5, "Bundle", 1, 32, 38],
                ["Raw Banana", "Veg", 6, "Piece", 1, 42, 52],
                ["Yellow Capsicum", "Veg", 2, "kg", 0.25, 85, 100],
                ["Papaya", "Fruit", 3, "kg", 1, 65, 75],
                ["Beetroot Ooty", "Veg", 2, "kg", 0.5, 50, 60],
                ["Rose Apple", "Fruit", 1, "kg", 0.25, 90, 110],
            ]
        },
    )

    out_dir = tmp_path / "out"
    res = _run_cli([
        "run",
        "--products", str(products),
        "--farmer", str(farmer),
        "--config", str(REPO_CONFIG),
        "--out", str(out_dir),
    ])
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"

    rwb = openpyxl.load_workbook(out_dir / "report.xlsx")
    matched = list(rwb["Updated"].iter_rows(min_row=2, values_only=True))
    ambiguous = list(rwb["Ambiguous"].iter_rows(min_row=2, values_only=True))
    unmatched = list(rwb["Unmatched"].iter_rows(min_row=2, values_only=True))
    rwb.close()

    matched_names = [row[4] for row in matched]
    assert set(matched_names) == {"Palak", "Raw Banana", "Yellow Capsicum"}

    ambiguous_names = [row[1] for row in ambiguous]
    assert ambiguous_names == ["Papaya"]

    unmatched_names = [row[1] for row in unmatched]
    assert set(unmatched_names) == {"Beetroot Ooty", "Rose Apple"}
