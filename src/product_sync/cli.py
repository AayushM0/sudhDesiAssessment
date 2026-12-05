from __future__ import annotations

import argparse
import logging
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from product_sync.cleaner import clean
from product_sync.config import Config, load_config
from product_sync.loader import load_sheet, prepare_workbook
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
    VerificationError,
)
from product_sync.reporter import write_report
from product_sync.updater import apply


def _norm_key_text(val: Any) -> str:
    if val is None:
        return ""
    return re.sub(r"\s+", " ", str(val).strip().lower())


def _exact_match_decisions(
    farmer_df: pd.DataFrame,
    products_df: pd.DataFrame,
) -> list[dict[str, Any]]:
    """Slice 01 exact-match resolver on (normalized name, normalized unit)."""
    prod_index: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for _, prow in products_df.iterrows():
        key = (_norm_key_text(prow.get("name")), _norm_key_text(prow.get("size_unit")))
        prod_index.setdefault(key, []).append({
            "product_row": int(prow["row_id"]),
            "product_name": str(prow.get("name_raw") or prow.get("name") or ""),
            "variant_label": str(prow.get("variant") or ""),
            "item_code": str(prow.get("item_code") or ""),
            "product_id": str(prow.get("product_id") or ""),
            "size": f"{prow.get('size_qty') or ''} {prow.get('size_unit') or ''}".strip(),
            "score": 100.0,
        })

    decisions: list[dict[str, Any]] = []
    for _, frow in farmer_df.iterrows():
        f_row_id = int(frow["row_id"])
        f_name = str(frow.get("name_raw") or frow.get("name") or "")
        f_unit = _norm_key_text(frow.get("unit"))
        key = (_norm_key_text(frow.get("name")), f_unit)
        cands = prod_index.get(key, [])

        if len(cands) == 1:
            c = cands[0]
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
        elif len(cands) > 1:
            decisions.append({
                "status": "AMBIGUOUS",
                "farmer_row": f_row_id,
                "farmer_name": f_name,
                "size": f_unit,
                "reason_codes": ["DUPLICATE_PRODUCT"],
                "alts": cands[:3],
            })
        else:
            decisions.append({
                "status": "UNMATCHED",
                "farmer_row": f_row_id,
                "farmer_name": f_name,
                "size": f_unit,
                "reason_codes": ["NO_EXACT_MATCH"],
                "best_candidate_name": "",
                "best_candidate_score": "",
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

        decisions = _exact_match_decisions(f_df, p_df)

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
