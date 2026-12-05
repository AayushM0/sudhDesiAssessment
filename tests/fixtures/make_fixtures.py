from __future__ import annotations

from pathlib import Path
from typing import Any
import openpyxl


def make_workbook(
    path: Path,
    sheets: dict[str, list[list[Any]]],
    *,
    ooxml_as_xls: bool = False,
) -> Path:
    """Create an Excel workbook at `path` from a mapping of sheet_name -> rows.

    If `ooxml_as_xls` is True (or `path.suffix == ".xls"`), writes valid OOXML
    bytes via a temporary `.xlsx` and renames to `path` (mirroring the
    assignment's mislabeled `.xls` files).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    first = True
    for sheet_name, rows in sheets.items():
        if first:
            ws = wb.active
            ws.title = sheet_name
            first = False
        else:
            ws = wb.create_sheet(title=sheet_name)
        for r_idx, row in enumerate(rows, start=1):
            for c_idx, val in enumerate(row, start=1):
                ws.cell(row=r_idx, column=c_idx, value=val)

    if ooxml_as_xls or path.suffix.lower() == ".xls":
        tmp_xlsx = path.with_suffix(".tmp.xlsx")
        wb.save(tmp_xlsx)
        if path.exists():
            path.unlink()
        tmp_xlsx.rename(path)
    else:
        wb.save(path)
    return path


def make_products_workbook(
    path: Path,
    *,
    sheet_name: str = "Products",
    title_rows: int = 0,
    trailing_blank_rows: int = 0,
    include_stock: bool = True,
    ooxml_as_xls: bool = False,
) -> Path:
    """Create a synthetic products catalogue workbook."""
    headers = [
        "parent_product_name",
        "child_product_name",
        "price",
        "mrp_price",
        "quantity",
        "unit",
        "item_code",
        "product_id",
        "Category",
        "notes_formula",
    ]
    if include_stock:
        headers.insert(4, "stock")

    rows: list[list[Any]] = []
    for i in range(title_rows):
        rows.append([f"Title row {i + 1}"])
    rows.append(headers)

    data_rows = [
        ["Palak", "Palak 250g", 30, 35, 100, 250, "g", "IC001", "007", "Vegetables", "=1+1"],
        ["Raw Banana", "Raw Banana 500g", 40, 50, 10, 500, "g", "IC002", "008", "Vegetables", "=C2+1"],
        ["Tomato", "Tomato 1kg", 50, 60, 20, 1, "kg", "IC003", "009", "Vegetables", "=10*2"],
        ["Dup Item", "Dup A", 10, 12, 5, 1, "pcs", "IC004", "010", "Other", "ok"],
        ["Dup Item", "Dup B", 12, 15, 6, 1, "pcs", "IC005", "011", "Other", "ok"],
    ]
    if not include_stock:
        for r in data_rows:
            del r[4]

    rows.extend(data_rows)
    for _ in range(trailing_blank_rows):
        rows.append([None, "   ", None])

    return make_workbook(path, {sheet_name: rows}, ooxml_as_xls=ooxml_as_xls)


def make_farmer_workbook(
    path: Path,
    *,
    sheet_name: str = "Product Orders",
    title_rows: int = 0,
    ooxml_as_xls: bool = False,
) -> Path:
    """Create a synthetic farmer extract workbook."""
    headers = [
        "Product name",
        "Product Category",
        "Delivered Qnty",
        "Unit",
        "Pack Size",
        "Sale Price",
        "MRP",
    ]
    rows: list[list[Any]] = []
    for i in range(title_rows):
        rows.append([f"Farmer Title {i + 1}"])
    rows.append(headers)

    rows.extend([
        ["  palak  ", "Vegetables", 5, "g", 1, 32, 38],
        ["Raw Banana", "Vegetables", 3, "g", 1, 45, 55],
        ["Unknown Veg", "Vegetables", 2, "kg", 1, 80, 90],
        ["Dup Item", "Other", 4, "pcs", 1, 11, 14],
    ])
    return make_workbook(path, {sheet_name: rows}, ooxml_as_xls=ooxml_as_xls)
