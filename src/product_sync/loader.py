from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any, Literal

import openpyxl
import pandas as pd
from rapidfuzz import fuzz

from product_sync.config import Config
from product_sync.models import InputError, LoadedSheet, PreparedFile

_ZIP_MAGIC = b"PK\x03\x04"
_BIFF_MAGIC = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"


def _normalize_header(text: Any) -> str:
    if text is None:
        return ""
    s = str(text).strip().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def sniff_format(path: Path) -> Literal["xlsx", "xlsm", "biff", "unknown"]:
    """Detect Excel file format from magic bytes and zip contents."""
    path = Path(path)
    if not path.is_file():
        return "unknown"

    with path.open("rb") as f:
        header = f.read(8)

    if header.startswith(_BIFF_MAGIC):
        return "biff"

    if header.startswith(_ZIP_MAGIC):
        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = set(zf.namelist())
            if "[Content_Types].xml" in names and "xl/workbook.xml" in names:
                if "xl/vbaProject.bin" in names:
                    return "xlsm"
                return "xlsx"
        except zipfile.BadZipFile:
            return "unknown"

    return "unknown"


def _convert_biff_fallback(path: Path, out_xlsx: Path) -> None:
    """Convert a true BIFF .xls file via LibreOffice or xlrd fallback."""
    soffice = shutil.which("soffice")
    if soffice:
        proc = subprocess.run(
            [soffice, "--headless", "--convert-to", "xlsx", "--outdir", str(out_xlsx.parent), str(path)],
            capture_output=True,
            text=True,
        )
        converted = out_xlsx.parent / f"{path.stem}.xlsx"
        if proc.returncode == 0 and converted.is_file():
            if converted != out_xlsx:
                converted.replace(out_xlsx)
            return

    try:
        import xlrd  # type: ignore[import-not-found]
    except ImportError as exc:
        raise InputError(
            f"File '{path}' is legacy BIFF .xls and neither 'soffice' nor 'xlrd' is available to convert it."
        ) from exc

    book = xlrd.open_workbook(str(path))
    wb = openpyxl.Workbook()
    first = True
    for sheet in book.sheets():
        ws = wb.active if first else wb.create_sheet(title=sheet.name)
        if first:
            ws.title = sheet.name
            first = False
        for r in range(sheet.nrows):
            for c in range(sheet.ncols):
                ws.cell(row=r + 1, column=c + 1, value=sheet.cell_value(r, c))
    wb.save(out_xlsx)


def prepare_workbook(path: Path, tmp_dir: Path) -> PreparedFile:
    """Copy or convert an input workbook to a clean .xlsx/.xlsm working path."""
    path = Path(path)
    if not path.is_file():
        raise InputError(f"Input file not found: {path}")

    fmt = sniff_format(path)
    if fmt == "unknown":
        raise InputError(f"Unsupported or unrecognized Excel file format: {path}")

    tmp_dir = Path(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    if fmt in {"xlsx", "xlsm"}:
        working_path = tmp_dir / f"{path.stem}.{fmt}"
        shutil.copy2(path, working_path)
        return PreparedFile(working_path=working_path, original_path=path, fmt=fmt, warnings=warnings)

    # biff
    working_path = tmp_dir / f"{path.stem}.xlsx"
    _convert_biff_fallback(path, working_path)
    warnings.append("LEGACY_XLS_FORMATTING_LOST: converted legacy BIFF .xls to .xlsx")
    return PreparedFile(working_path=working_path, original_path=path, fmt="biff", warnings=warnings)


def _match_headers_in_row(
    row_values: list[Any],
    col_aliases: dict[str, tuple[str, ...]],
    fuzzy_min_score: int,
) -> tuple[dict[str, int], dict[str, str]]:
    """Map logical column names to 1-based column indices for one candidate header row."""
    norm_headers: dict[int, str] = {}
    for idx, val in enumerate(row_values, start=1):
        norm = _normalize_header(val)
        if norm:
            norm_headers[idx] = norm

    assigned: dict[str, int] = {}
    used_cols: set[int] = set()

    # Pass 1: exact normalized alias match
    for logical_col, aliases in col_aliases.items():
        norm_aliases = {_normalize_header(a) for a in aliases if _normalize_header(a)}
        for col_idx, header_norm in norm_headers.items():
            if col_idx in used_cols:
                continue
            if header_norm in norm_aliases:
                assigned[logical_col] = col_idx
                used_cols.add(col_idx)
                break

    # Pass 2: fuzzy token_sort_ratio against unused headers only
    for logical_col, aliases in col_aliases.items():
        if logical_col in assigned or not aliases:
            continue
        norm_aliases = [_normalize_header(a) for a in aliases if _normalize_header(a)]
        best_col: int | None = None
        best_score = -1.0
        for col_idx, header_norm in norm_headers.items():
            if col_idx in used_cols:
                continue
            for alias_norm in norm_aliases:
                score = fuzz.token_sort_ratio(alias_norm, header_norm)
                if score >= fuzzy_min_score and score > best_score:
                    best_score = score
                    best_col = col_idx
        if best_col is not None:
            assigned[logical_col] = best_col
            used_cols.add(best_col)

    raw_by_col = {
        str(idx): ("" if val is None else str(val))
        for idx, val in enumerate(row_values, start=1)
    }
    return assigned, raw_by_col


def _best_header_candidate(
    row_values: list[Any],
    aliases: tuple[str, ...],
) -> tuple[str, float]:
    norm_aliases = [_normalize_header(a) for a in aliases if _normalize_header(a)]
    best_header = ""
    best_score = 0.0
    for val in row_values:
        if val is None:
            continue
        h_str = str(val).strip()
        h_norm = _normalize_header(val)
        if not h_norm:
            continue
        for a_norm in norm_aliases:
            score = fuzz.token_sort_ratio(a_norm, h_norm)
            if score > best_score:
                best_score = score
                best_header = h_str
    return best_header, best_score


def _is_blank_row(values: tuple[Any, ...]) -> bool:
    for v in values:
        if v is None:
            continue
        if isinstance(v, str) and not v.strip():
            continue
        return False
    return True


def load_sheet(
    prepared: PreparedFile,
    sheet: str | None,
    cfg: Config,
    role: Literal["products", "farmer"],
) -> LoadedSheet:
    """Load a worksheet, detect its header row, and return normalized data rows."""
    sha256 = hashlib.sha256(prepared.original_path.read_bytes()).hexdigest()
    data_only = role == "farmer"

    wb = openpyxl.load_workbook(prepared.working_path, data_only=data_only)
    try:
        if sheet is None:
            ws = wb.worksheets[0]
            sheet_name = ws.title
        else:
            if sheet not in wb.sheetnames:
                raise InputError(
                    f"Sheet '{sheet}' not found in '{prepared.original_path.name}'. "
                    f"Available sheets: {wb.sheetnames}"
                )
            ws = wb[sheet]
            sheet_name = sheet

        col_aliases = cfg.columns.products if role == "products" else cfg.columns.farmer
        required_cols = cfg.columns.required_products if role == "products" else cfg.columns.required_farmer

        search_limit = min(cfg.files.header_search_rows, ws.max_row or 1)
        best_row_idx = 1
        best_assigned: dict[str, int] = {}
        best_req_count = -1
        best_row_values: list[Any] = []

        for r_idx in range(1, search_limit + 1):
            row_vals = [ws.cell(row=r_idx, column=c).value for c in range(1, (ws.max_column or 1) + 1)]
            assigned, _ = _match_headers_in_row(
                row_vals, col_aliases, cfg.columns.header_fuzzy_min_score
            )
            req_count = sum(1 for c in required_cols if c in assigned)
            if req_count > best_req_count:
                best_req_count = req_count
                best_row_idx = r_idx
                best_assigned = assigned
                best_row_values = row_vals

        missing_req = [c for c in required_cols if c not in best_assigned]
        if missing_req:
            details = []
            for col in missing_req:
                closest_h, closest_s = _best_header_candidate(best_row_values, col_aliases.get(col, ()))
                details.append(f"{col} (closest header: '{closest_h}', score: {closest_s:.1f})")
            raise InputError(
                f"Missing required {role} columns on header row {best_row_idx} "
                f"of '{prepared.original_path.name}': {', '.join(details)}"
            )

        # Read data rows after best_row_idx
        max_col = ws.max_column or 1
        raw_rows: list[tuple[int, tuple[Any, ...]]] = []
        for r_idx in range(best_row_idx + 1, (ws.max_row or best_row_idx) + 1):
            vals = tuple(ws.cell(row=r_idx, column=c).value for c in range(1, max_col + 1))
            raw_rows.append((r_idx, vals))
    finally:
        wb.close()

    warnings = list(prepared.warnings)

    # Identify trailing and interior blank rows
    trailing_blanks = 0
    while raw_rows and _is_blank_row(raw_rows[-1][1]):
        raw_rows.pop()
        trailing_blanks += 1

    kept_rows: list[tuple[int, tuple[Any, ...]]] = []
    interior_blanks = 0
    for r_idx, vals in raw_rows:
        if _is_blank_row(vals):
            interior_blanks += 1
        else:
            kept_rows.append((r_idx, vals))

    if trailing_blanks:
        warnings.append(f"TRAILING_BLANK_ROWS: dropped {trailing_blanks} trailing blank row(s)")
    if interior_blanks:
        warnings.append(f"INTERIOR_BLANK_ROWS: dropped {interior_blanks} interior blank row(s)")

    records: list[dict[str, Any]] = []
    all_logical = list(col_aliases.keys())
    for r_idx, vals in kept_rows:
        rec: dict[str, Any] = {"row_id": r_idx}
        for logical_col in all_logical:
            col_idx = best_assigned.get(logical_col)
            rec[logical_col] = vals[col_idx - 1] if col_idx is not None else None
        records.append(rec)

    cols = ["row_id"] + all_logical
    df = pd.DataFrame(records, columns=cols, dtype=object)

    return LoadedSheet(
        df=df,
        header_row=best_row_idx,
        col_index=best_assigned,
        sheet_name=sheet_name,
        path_sha256=sha256,
        working_path=prepared.working_path,
        fmt=prepared.fmt,
        warnings=warnings,
    )
