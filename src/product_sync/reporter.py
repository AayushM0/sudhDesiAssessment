from __future__ import annotations

from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
from openpyxl.utils import get_column_letter

from product_sync.models import Issue


_UPDATED_HEADERS = [
    "farmer_row",
    "product_row",
    "item_code",
    "product_id",
    "farmer_name",
    "product_name",
    "variant_label",
    "size",
    "tier",
    "score",
    "old_sale_price",
    "new_sale_price",
    "old_mrp",
    "new_mrp",
    "stock_before",
    "delivered_raw",
    "packs",
    "stock_increment",
    "stock_after",
    "warnings",
]

_AMBIGUOUS_HEADERS = [
    "farmer_row",
    "farmer_name",
    "size",
    "reason_codes",
    "alt1_row",
    "alt1_name",
    "alt1_score",
    "alt2_row",
    "alt2_name",
    "alt2_score",
    "alt3_row",
    "alt3_name",
    "alt3_score",
    "Reviewer choice (product row)",
]

_UNMATCHED_HEADERS = [
    "farmer_row",
    "farmer_name",
    "size",
    "reason",
    "best_candidate_name",
    "best_candidate_score",
]

_ISSUES_HEADERS = [
    "severity",
    "file",
    "row",
    "column",
    "raw_value",
    "issue",
    "action",
]

EMPTY_CHANGELOG_COLUMNS = [
    "farmer_row",
    "product_row",
    "item_code",
    "product_id",
    "farmer_name",
    "product_name",
    "variant_label",
    "size",
    "tier",
    "score",
    "old_sale_price",
    "new_sale_price",
    "old_mrp",
    "new_mrp",
    "stock_before",
    "delivered_raw",
    "packs",
    "stock_increment",
    "stock_after",
    "warnings",
]


def _safe_excel_val(val: Any) -> Any:
    if val is None or val is pd.NA:
        return None
    if not isinstance(val, (str, bytes, list, dict, tuple)) and pd.isna(val):
        return None
    return val


def _style_sheet(ws: openpyxl.worksheet.worksheet.Worksheet) -> None:
    ws.freeze_panes = "A2"
    max_col = ws.max_column or 1
    max_row = ws.max_row or 1
    ws.auto_filter.ref = f"A1:{get_column_letter(max_col)}{max_row}"
    for col_idx in range(1, max_col + 1):
        col_letter = get_column_letter(col_idx)
        max_len = 0
        for row_idx in range(1, max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is not None:
                max_len = max(max_len, len(str(val)))
        ws.column_dimensions[col_letter].width = min(max(max_len + 2, 12), 50)


def write_report(
    path: Path,
    decisions: list[dict[str, Any]],
    change_log: list[dict[str, Any]],
    issues: list[Issue],
    farmer: pd.DataFrame,
    products: pd.DataFrame,
    summary: dict[str, Any],
) -> None:
    """Write report.xlsx (5 sheets) and change_log.csv."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()

    # 1. Summary
    ws_sum = wb.active
    ws_sum.title = "Summary"
    ws_sum.append(["metric", "value"])
    for k, v in summary.items():
        ws_sum.append([k, str(v) if isinstance(v, (list, dict)) else v])
    _style_sheet(ws_sum)

    # 2. Updated
    ws_upd = wb.create_sheet("Updated")
    ws_upd.append(_UPDATED_HEADERS)
    cl_by_f_row = {int(c["farmer_row"]): c for c in change_log}
    for dec in decisions:
        if dec.get("status") != "MATCHED":
            continue
        f_row = int(dec["farmer_row"])
        cl = cl_by_f_row.get(f_row, {})
        ws_upd.append([
            f_row,
            dec.get("product_row"),
            dec.get("item_code", ""),
            dec.get("product_id", ""),
            dec.get("farmer_name", ""),
            dec.get("product_name", ""),
            dec.get("variant_label", ""),
            dec.get("size", ""),
            dec.get("tier", "EXACT"),
            round(float(dec.get("score", 100.0)), 1),
            cl.get("old_sale_price"),
            cl.get("new_sale_price"),
            cl.get("old_mrp"),
            cl.get("new_mrp"),
            cl.get("stock_before"),
            cl.get("delivered_raw"),
            cl.get("packs"),
            cl.get("stock_increment"),
            cl.get("stock_after"),
            ", ".join(w for w in (dec.get("warnings", ""), cl.get("warnings", "")) if w),
        ])
    _style_sheet(ws_upd)

    # 3. Ambiguous
    ws_amb = wb.create_sheet("Ambiguous")
    ws_amb.append(_AMBIGUOUS_HEADERS)
    for dec in decisions:
        if dec.get("status") != "AMBIGUOUS":
            continue
        alts = dec.get("alts", [])
        row_vals: list[Any] = [
            dec.get("farmer_row"),
            dec.get("farmer_name", ""),
            dec.get("size", ""),
            ",".join(dec.get("reason_codes", [])),
        ]
        for i in range(3):
            if i < len(alts):
                row_vals.extend([
                    alts[i].get("product_row"),
                    alts[i].get("product_name", ""),
                    round(float(alts[i].get("score", 0.0)), 1),
                ])
            else:
                row_vals.extend(["", "", ""])
        row_vals.append("")
        ws_amb.append(row_vals)
    _style_sheet(ws_amb)

    # 4. Unmatched
    ws_unm = wb.create_sheet("Unmatched")
    ws_unm.append(_UNMATCHED_HEADERS)
    for dec in decisions:
        if dec.get("status") != "UNMATCHED":
            continue
        ws_unm.append([
            dec.get("farmer_row"),
            dec.get("farmer_name", ""),
            dec.get("size", ""),
            ",".join(dec.get("reason_codes", [])),
            dec.get("best_candidate_name", ""),
            dec.get("best_candidate_score", ""),
        ])
    _style_sheet(ws_unm)

    # 5. Data Issues
    ws_iss = wb.create_sheet("Data Issues")
    ws_iss.append(_ISSUES_HEADERS)
    for iss in issues:
        ws_iss.append([
            iss.severity,
            iss.file,
            iss.row_id,
            iss.column,
            _safe_excel_val(iss.raw_value),
            iss.issue,
            iss.action,
        ])
    _style_sheet(ws_iss)

    wb.save(path)
    wb.close()

    # change_log.csv
    changelog_path = path.parent / "change_log.csv"
    if change_log:
        cl_df = pd.DataFrame(change_log)
    else:
        cl_df = pd.DataFrame(columns=EMPTY_CHANGELOG_COLUMNS)
    cl_df.to_csv(changelog_path, index=False)
