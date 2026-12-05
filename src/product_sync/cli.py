from __future__ import annotations

import argparse
import logging
import math
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from product_sync.attributes import add_attributes
from product_sync.cleaner import clean
from product_sync.config import Config, load_config
from product_sync.loader import load_sheet, prepare_workbook
from product_sync.matcher import gate
from product_sync.models import (
    EXIT_ALREADY_APPLIED,
    EXIT_CONFIG,
    EXIT_ERR,
    EXIT_INPUT,
    EXIT_OK,
    EXIT_VERIFICATION,
    AlreadyAppliedError,
    ConfigError,
    InputError,
    Size,
    VerificationError,
)
from product_sync.reporter import write_report
from product_sync.updater import apply


def _norm_key_text(val: Any) -> str:
    if val is None:
        return ""
    return re.sub(r"\s+", " ", str(val).strip().lower())


def _format_size_str(qty: Any, unit: Any) -> str:
    q_str = (
        ""
        if qty is None or (isinstance(qty, float) and math.isnan(qty))
        else (f"{qty:g}" if isinstance(qty, float) else str(qty).strip())
    )
    u_str = (
        ""
        if unit is None or (isinstance(unit, float) and math.isnan(unit))
        else str(unit).strip()
    )
    return f"{q_str} {u_str}".strip()


def _row_size(row: pd.Series) -> Size:
    b_qty = row.get("size_base_qty")
    if b_qty is not None and isinstance(b_qty, float) and math.isnan(b_qty):
        b_qty = None
    b_unit = row.get("size_base_unit")
    if isinstance(b_unit, float) and math.isnan(b_unit):
        b_unit = None
    kind = row.get("size_kind")
    if isinstance(kind, float) and math.isnan(kind):
        kind = None
    source = row.get("size_source") or "none"
    flag = row.get("size_flag")
    if isinstance(flag, float) and math.isnan(flag):
        flag = None
    return Size(
        base_qty=float(b_qty) if b_qty is not None else None,
        base_unit=str(b_unit) if b_unit is not None else None,
        kind=str(kind) if kind is not None else None,
        source=source,
        flag=str(flag) if flag is not None else None,
    )


def _exact_match_decisions(
    farmer_df: pd.DataFrame,
    products_df: pd.DataFrame,
    cfg: Config,
) -> list[dict[str, Any]]:
    """Exact-name resolver with Slice 02 size/unit-kind safety gate."""
    prod_index: dict[str, list[dict[str, Any]]] = {}
    for _, prow in products_df.iterrows():
        key = _norm_key_text(prow.get("name"))
        prod_index.setdefault(key, []).append({
            "product_row": int(prow["row_id"]),
            "product_name": str(prow.get("name_raw") or prow.get("name") or ""),
            "variant_label": str(prow.get("variant") or ""),
            "item_code": str(prow.get("item_code") or ""),
            "product_id": str(prow.get("product_id") or ""),
            "size": _format_size_str(prow.get("size_qty"), prow.get("size_unit")),
            "size_obj": _row_size(prow),
            "score": 100.0,
        })

    decisions: list[dict[str, Any]] = []
    for _, frow in farmer_df.iterrows():
        f_row_id = int(frow["row_id"])
        f_name = str(frow.get("name_raw") or frow.get("name") or "")
        f_size_str = _format_size_str(frow.get("pack_size"), frow.get("unit"))
        f_size = _row_size(frow)
        key = _norm_key_text(frow.get("name"))
        cands = prod_index.get(key, [])

        if not cands:
            decisions.append({
                "status": "UNMATCHED",
                "farmer_row": f_row_id,
                "farmer_name": f_name,
                "size": f_size_str,
                "reason_codes": ["NO_EXACT_MATCH"],
                "best_candidate_name": "",
                "best_candidate_score": "",
            })
            continue

        ok_cands: list[dict[str, Any]] = []
        partial_cands: list[tuple[dict[str, Any], str]] = []
        rejected_cands: list[tuple[dict[str, Any], str]] = []
        for c in cands:
            g_status, g_reason = gate(f_size, c["size_obj"], cfg)
            if g_status == "OK":
                ok_cands.append(c)
            elif g_status == "PARTIAL":
                partial_cands.append((c, g_reason or "SIZE_UNCONFIRMED"))
            else:
                rejected_cands.append((c, g_reason or "SIZE_MISMATCH"))

        if len(ok_cands) == 1:
            c = ok_cands[0]
            packs_val = frow.get("packs")
            if isinstance(packs_val, float) and math.isnan(packs_val):
                packs_val = None
            if (
                cfg.stock.stock_mode == "packs"
                and packs_val is not None
                and not bool(frow.get("packs_integral"))
            ):
                decisions.append({
                    "status": "AMBIGUOUS",
                    "farmer_row": f_row_id,
                    "farmer_name": f_name,
                    "size": f_size_str,
                    "reason_codes": ["PACK_COUNT_FRACTIONAL"],
                    "alts": ok_cands[:3],
                })
            else:
                decisions.append({
                    "status": "MATCHED",
                    "farmer_row": f_row_id,
                    "farmer_name": f_name,
                    "product_row": c["product_row"],
                    "product_name": c["product_name"],
                    "variant_label": c["variant_label"],
                    "item_code": c["item_code"],
                    "product_id": c["product_id"],
                    "size": c["size"],
                    "tier": "EXACT",
                    "score": 100.0,
                    "reason_codes": [],
                })
        elif len(ok_cands) > 1:
            decisions.append({
                "status": "AMBIGUOUS",
                "farmer_row": f_row_id,
                "farmer_name": f_name,
                "size": f_size_str,
                "reason_codes": ["DUPLICATE_PRODUCT"],
                "alts": ok_cands[:3],
            })
        elif partial_cands:
            reasons = list(dict.fromkeys(r for _, r in partial_cands))
            decisions.append({
                "status": "AMBIGUOUS",
                "farmer_row": f_row_id,
                "farmer_name": f_name,
                "size": f_size_str,
                "reason_codes": reasons,
                "alts": [c for c, _ in partial_cands[:3]],
            })
        else:
            best_c, best_reason = rejected_cands[0]
            decisions.append({
                "status": "UNMATCHED",
                "farmer_row": f_row_id,
                "farmer_name": f_name,
                "size": f_size_str,
                "reason_codes": [best_reason],
                "best_candidate_name": best_c["product_name"],
                "best_candidate_score": best_c["score"],
            })
    return decisions


def _cmd_check(args: argparse.Namespace, cfg: Config) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        p_prep = prepare_workbook(Path(args.products), tmp_dir)
        f_prep = prepare_workbook(Path(args.farmer), tmp_dir)
        p_loaded = load_sheet(p_prep, cfg.files.products_sheet, cfg, "products")
        f_loaded = load_sheet(f_prep, cfg.files.farmer_sheet, cfg, "farmer")

    print(f"Products: format={p_loaded.fmt}, sheet={p_loaded.sheet_name!r}, header_row={p_loaded.header_row}, rows={len(p_loaded.df)}")
    print(f"  columns={p_loaded.col_index}")
    print(f"Farmer:   format={f_loaded.fmt}, sheet={f_loaded.sheet_name!r}, header_row={f_loaded.header_row}, rows={len(f_loaded.df)}")
    print(f"  columns={f_loaded.col_index}")
    return EXIT_OK


def _cmd_run(args: argparse.Namespace, cfg: Config) -> int:
    out_dir = Path(args.out) if args.out else Path(cfg.paths.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(out_dir / "run.log", encoding="utf-8"),
        ],
        force=True,
    )

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        p_prep = prepare_workbook(Path(args.products), tmp_dir)
        f_prep = prepare_workbook(Path(args.farmer), tmp_dir)
        p_loaded = load_sheet(p_prep, cfg.files.products_sheet, cfg, "products")
        f_loaded = load_sheet(f_prep, cfg.files.farmer_sheet, cfg, "farmer")

        p_df, p_issues = clean(p_loaded, "products", cfg)
        f_df, f_issues = clean(f_loaded, "farmer", cfg)

        p_df = add_attributes(p_df, "products", cfg)
        f_df = add_attributes(f_df, "farmer", cfg)

        decisions = _exact_match_decisions(f_df, p_df, cfg)

        updated_path = out_dir / "updated_products.xlsx"
        result = apply(
            decisions,
            f_df,
            p_loaded,
            updated_path,
            cfg,
            force=bool(args.force),
            dry_run=bool(args.dry_run),
            farmer_sha256=f_loaded.path_sha256,
        )

    all_issues = [*p_issues, *f_issues, *result.issues]
    matched = sum(1 for d in decisions if d["status"] == "MATCHED")
    ambiguous = sum(1 for d in decisions if d["status"] == "AMBIGUOUS")
    unmatched = sum(1 for d in decisions if d["status"] == "UNMATCHED")

    summary = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "products_file": Path(args.products).name,
        "products_sha256": p_loaded.path_sha256,
        "products_format": p_loaded.fmt,
        "farmer_file": Path(args.farmer).name,
        "farmer_sha256": f_loaded.path_sha256,
        "farmer_format": f_loaded.fmt,
        "stock_mode": cfg.stock.stock_mode,
        "farmer_rows": len(f_df),
        "matched": matched,
        "ambiguous": ambiguous,
        "unmatched": unmatched,
        "verified_cells": result.verified_cells,
        "dropped_parts": result.dropped_parts,
        "dry_run": bool(args.dry_run),
    }

    report_path = out_dir / "report.xlsx"
    write_report(report_path, decisions, result.change_log, all_issues, f_df, p_df, summary)

    logging.info(
        "Sync complete: matched=%d ambiguous=%d unmatched=%d verified_cells=%d",
        matched,
        ambiguous,
        unmatched,
        result.verified_cells,
    )
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="product_sync", description="Product catalogue sync CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Validate config and inspect input workbooks")
    p_check.add_argument("--products", required=True, help="Path to products workbook")
    p_check.add_argument("--farmer", required=True, help="Path to farmer extract workbook")
    p_check.add_argument("--config", default="config.yaml", help="Path to config.yaml")

    p_run = sub.add_parser("run", help="Run product catalogue sync")
    p_run.add_argument("--products", required=True, help="Path to products workbook")
    p_run.add_argument("--farmer", required=True, help="Path to farmer extract workbook")
    p_run.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    p_run.add_argument("--out", default=None, help="Output directory")
    p_run.add_argument("--dry-run", action="store_true", help="Do not write updated_products.xlsx")
    p_run.add_argument("--force", action="store_true", help="Bypass idempotency ledger check")
    p_run.add_argument("--verbose", action="store_true", help="Enable debug logging")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        cfg = load_config(Path(args.config))
        if args.command == "check":
            return _cmd_check(args, cfg)
        if args.command == "run":
            return _cmd_run(args, cfg)
        return EXIT_ERR
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except InputError as exc:
        print(f"Input error: {exc}", file=sys.stderr)
        return EXIT_INPUT
    except AlreadyAppliedError as exc:
        print(f"Already applied: {exc}", file=sys.stderr)
        return EXIT_ALREADY_APPLIED
    except VerificationError as exc:
        print(f"Verification failed: {exc}", file=sys.stderr)
        return EXIT_VERIFICATION
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return EXIT_ERR
