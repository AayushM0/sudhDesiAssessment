from __future__ import annotations

import json
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd

from product_sync.config import Config
from product_sync.models import (
    AlreadyAppliedError,
    Issue,
    LoadedSheet,
    UpdateResult,
    VerificationError,
)


def _ledger_path(out_path: Path, cfg: Config) -> Path:
    configured = Path(cfg.safety.idempotency_ledger)
    if configured.is_absolute():
        return configured
    if out_path.parent != Path(cfg.paths.output_dir):
        return out_path.parent / configured.name
    return configured


def _load_ledger(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _append_ledger(path: Path, entry: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = _load_ledger(path)
    entries.append(entry)
    path.write_text(json.dumps(entries, indent=2), encoding="utf-8")


def _is_formula(val: Any) -> bool:
    return isinstance(val, str) and val.startswith("=")


def _is_numeric(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _apply_price_field(
    ws: Any,
    sheet_name: str,
    p_row_id: int,
    f_row_id: int,
    col_idx: int,
    field_name: str,
    old_val: Any,
    new_val: Any,
    cfg: Config,
    intended_writes: set[tuple[str, int, int]],
    issues: list[Issue],
    row_warnings: list[str],
) -> tuple[Any, bool]:
    """Update a single price cell (sale_price or mrp) with formula/negative/jump checks."""
    if _is_formula(old_val):
        issues.append(Issue("WARN", "products", p_row_id, field_name, old_val, "TARGET_IS_FORMULA", "skipped"))
        return old_val, False
    if new_val is None or (isinstance(new_val, float) and pd.isna(new_val)):
        issues.append(Issue("INFO", "farmer", f_row_id, field_name, new_val, "PRICE_BLANK", "kept old value"))
        return old_val, False

    new_num = float(new_val)
    if new_num < 0:
        issues.append(Issue("WARN", "farmer", f_row_id, field_name, new_val, "NEGATIVE_PRICE", "skipped"))
        return old_val, False

    applied_val = round(new_num, cfg.cleaning.price_decimals)
    ws.cell(row=p_row_id, column=col_idx, value=applied_val)
    intended_writes.add((sheet_name, p_row_id, col_idx))

    if _is_numeric(old_val) and float(old_val) > 0 and applied_val > 0:
        old_num = float(old_val)
        ratio = cfg.cleaning.price_jump_ratio
        if applied_val / old_num > ratio or old_num / applied_val > ratio:
            issues.append(
                Issue("WARN", "products", p_row_id, field_name, applied_val, "PRICE_JUMP", f"{old_num} -> {applied_val}")
            )
            if "PRICE_JUMP" not in row_warnings:
                row_warnings.append("PRICE_JUMP")

    return applied_val, True


def _zip_parts(path: Path) -> set[str]:
    with zipfile.ZipFile(path, "r") as zf:
        return set(zf.namelist())


def _verify_preservation(
    original_path: Path,
    updated_path: Path,
    intended_writes: set[tuple[str, int, int]],
) -> int:
    """Compare every cell across all sheets; raise VerificationError on stray diffs."""
    wb_orig = openpyxl.load_workbook(original_path, data_only=False)
    wb_new = openpyxl.load_workbook(updated_path, data_only=False)
    verified_cells = 0
    try:
        if wb_orig.sheetnames != wb_new.sheetnames:
            raise VerificationError(
                f"Sheet names changed: {wb_orig.sheetnames} -> {wb_new.sheetnames}"
            )
        for sname in wb_orig.sheetnames:
            ws_o = wb_orig[sname]
            ws_n = wb_new[sname]
            max_r = max(ws_o.max_row or 0, ws_n.max_row or 0)
            max_c = max(ws_o.max_column or 0, ws_n.max_column or 0)
            for r in range(1, max_r + 1):
                for c in range(1, max_c + 1):
                    verified_cells += 1
                    if (sname, r, c) in intended_writes:
                        continue
                    v_o = ws_o.cell(row=r, column=c).value
                    v_n = ws_n.cell(row=r, column=c).value
                    if v_o != v_n:
                        raise VerificationError(
                            f"Unintended cell modification at {sname}!R{r}C{c}: "
                            f"{v_o!r} -> {v_n!r}"
                        )
    finally:
        wb_orig.close()
        wb_new.close()
    return verified_cells


def apply(
    decisions: list[dict[str, Any]],
    farmer: pd.DataFrame,
    products_loaded: LoadedSheet,
    out_path: Path,
    cfg: Config,
    *,
    force: bool = False,
    dry_run: bool = False,
    farmer_sha256: str = "",
) -> UpdateResult:
    """Apply MATCHED decisions to a copy of the products workbook and verify preservation."""
    out_path = Path(out_path)
    ledger = _ledger_path(out_path, cfg)

    already_applied_would_block = False
    if farmer_sha256 and not force:
        entries = _load_ledger(ledger)
        if any(e.get("farmer_sha256") == farmer_sha256 for e in entries):
            if not dry_run:
                raise AlreadyAppliedError(
                    f"Farmer file (sha256={farmer_sha256[:12]}...) was already applied. "
                    "Use --force to re-apply."
                )
            already_applied_would_block = True

    out_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = out_path.parent / f".tmp_{out_path.name}"
    shutil.copy2(products_loaded.working_path, temp_path)

    keep_vba = products_loaded.fmt == "xlsm"
    wb = openpyxl.load_workbook(temp_path, data_only=False, keep_vba=keep_vba)
    ws = wb[products_loaded.sheet_name]

    col_idx = products_loaded.col_index
    price_col = col_idx["sale_price"]
    mrp_col = col_idx["mrp"]
    stock_col = col_idx["stock"]

    intended_writes: set[tuple[str, int, int]] = set()
    change_log: list[dict[str, Any]] = []
    issues: list[Issue] = []
    warnings: list[str] = []
    updated_count = 0

    farmer_by_row = {int(r["row_id"]): r for _, r in farmer.iterrows()}

    try:
        for dec in decisions:
            if dec.get("status") != "MATCHED":
                continue

            f_row_id = int(dec["farmer_row"])
            p_row_id = int(dec["product_row"])
            f_row = farmer_by_row[f_row_id]

            old_price = ws.cell(row=p_row_id, column=price_col).value
            old_mrp = ws.cell(row=p_row_id, column=mrp_col).value
            old_stock_raw = ws.cell(row=p_row_id, column=stock_col).value

            new_price_val = f_row.get("sale_price")
            new_mrp_val = f_row.get("mrp")
            delivered_raw = f_row.get("delivered")
            pack_size_val = f_row.get("pack_size")

            row_warnings: list[str] = []

            # Sale price & MRP
            applied_price, price_updated = _apply_price_field(
                ws, products_loaded.sheet_name, p_row_id, f_row_id, price_col,
                "sale_price", old_price, new_price_val, cfg, intended_writes, issues, row_warnings,
            )
            applied_mrp, mrp_updated = _apply_price_field(
                ws, products_loaded.sheet_name, p_row_id, f_row_id, mrp_col,
                "mrp", old_mrp, new_mrp_val, cfg, intended_writes, issues, row_warnings,
            )
            if (price_updated or mrp_updated) and _is_numeric(applied_price) and _is_numeric(applied_mrp):
                if float(applied_price) > float(applied_mrp):
                    issues.append(
                        Issue("WARN", "products", p_row_id, "sale_price", applied_price, "SALE_GT_MRP", f"{applied_price} > {applied_mrp}")
                    )
                    if "SALE_GT_MRP" not in row_warnings:
                        row_warnings.append("SALE_GT_MRP")

            # Stock
            packs: float | None = None
            if "packs" in f_row.index:
                packs_val = f_row.get("packs")
                if packs_val is not None and not pd.isna(packs_val):
                    packs = float(packs_val)
            elif delivered_raw is not None and pack_size_val is not None and float(pack_size_val) > 0:
                packs = float(delivered_raw) / float(pack_size_val)

            inc: float | None = None
            if delivered_raw is not None:
                if cfg.stock.stock_mode == "packs":
                    if packs is not None:
                        inc = packs
                    else:
                        inc = float(delivered_raw)
                        issues.append(Issue("WARN", "farmer", f_row_id, "pack_size", pack_size_val, "PACK_SIZE_MISSING", "fell back to delivered"))
                else:
                    inc = float(delivered_raw)

            applied_stock = old_stock_raw
            if _is_formula(old_stock_raw):
                issues.append(Issue("WARN", "products", p_row_id, "stock", old_stock_raw, "TARGET_IS_FORMULA", "skipped"))
            elif inc is not None:
                if old_stock_raw is None or (isinstance(old_stock_raw, str) and not old_stock_raw.strip()):
                    old_stock_num = 0.0
                    issues.append(Issue("INFO", "products", p_row_id, "stock", old_stock_raw, "STOCK_BLANK_AS_ZERO", "treated as 0"))
                elif isinstance(old_stock_raw, (int, float)) and not isinstance(old_stock_raw, bool):
                    old_stock_num = float(old_stock_raw)
                else:
                    try:
                        old_stock_num = float(str(old_stock_raw).strip())
                    except ValueError:
                        old_stock_num = None  # type: ignore[assignment]
                        issues.append(Issue("WARN", "products", p_row_id, "stock", old_stock_raw, "STOCK_INVALID", "skipped"))

                if old_stock_num is not None:
                    new_stock_num = old_stock_num + inc
                    if float(old_stock_num).is_integer() and float(inc).is_integer():
                        applied_stock = int(round(new_stock_num))
                    else:
                        applied_stock = round(new_stock_num, cfg.cleaning.qty_decimals)
                    ws.cell(row=p_row_id, column=stock_col, value=applied_stock)
                    intended_writes.add((products_loaded.sheet_name, p_row_id, stock_col))

            updated_count += 1
            change_log.append({
                "farmer_row": f_row_id,
                "product_row": p_row_id,
                "farmer_name": f_row.get("name_raw", f_row.get("name", "")),
                "product_name": dec.get("product_name", ""),
                "old_sale_price": old_price,
                "new_sale_price": applied_price,
                "old_mrp": old_mrp,
                "new_mrp": applied_mrp,
                "stock_before": old_stock_raw,
                "delivered_raw": delivered_raw,
                "packs": packs,
                "stock_mode": cfg.stock.stock_mode,
                "stock_increment": inc,
                "stock_after": applied_stock,
                "warnings": ", ".join(row_warnings),
            })

        wb.save(temp_path)
    finally:
        wb.close()

    try:
        verified_cells = _verify_preservation(
            products_loaded.working_path, temp_path, intended_writes
        )
    except Exception:
        if temp_path.exists():
            temp_path.unlink()
        raise

    orig_parts = _zip_parts(products_loaded.working_path)
    new_parts = _zip_parts(temp_path)
    dropped_parts = sorted(orig_parts - new_parts)
    if dropped_parts:
        warnings.append(f"PRESERVATION_WARNING: dropped zip parts: {', '.join(dropped_parts)}")

    if dry_run:
        if temp_path.exists():
            temp_path.unlink()
        final_out = None
    else:
        if out_path.exists():
            out_path.unlink()
        temp_path.replace(out_path)
        final_out = out_path
        if farmer_sha256:
            _append_ledger(
                ledger,
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "farmer_sha256": farmer_sha256,
                    "out_path": str(out_path),
                    "updated_count": updated_count,
                },
            )

    return UpdateResult(
        out_path=final_out,
        updated_count=updated_count,
        verified_cells=verified_cells,
        dropped_parts=dropped_parts,
        warnings=warnings,
        change_log=change_log,
        issues=issues,
        already_applied_would_block=already_applied_would_block,
    )
