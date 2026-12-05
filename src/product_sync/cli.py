from __future__ import annotations

import argparse
import logging
import math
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
from product_sync.matcher import build_candidates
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
from product_sync.resolver import resolve
from product_sync.updater import apply


def _clean_text(val: Any) -> str:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return ""
    return str(val).strip()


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


def _parse_alt_pid_score(alt_str: str) -> tuple[int, float] | None:
    if not alt_str:
        return None
    head = alt_str.split(" ", 1)[0]
    if ":" not in head:
        return None
    pid_s, score_s = head.split(":", 1)
    return int(pid_s), float(score_s)


def _build_decisions(
    farmer_df: pd.DataFrame,
    products_df: pd.DataFrame,
    cfg: Config,
) -> list[dict[str, Any]]:
    """Run matcher.build_candidates -> resolver.resolve and format decisions for updater/reporter."""
    aliases_path = Path(cfg.paths.aliases)
    candidates = build_candidates(products_df, farmer_df, aliases_path, cfg)
    resolved = resolve(candidates, farmer_df, products_df, cfg)

    farmer_by_id = {int(r["row_id"]): r for _, r in farmer_df.iterrows()}
    prod_by_id = {int(r["row_id"]): r for _, r in products_df.iterrows()}
    best_rejected: dict[int, tuple[int, float, str]] = candidates.attrs.get("best_rejected", {})

    cands_by_farmer: dict[int, list[dict[str, Any]]] = {}
    if not candidates.empty:
        for _, crow in candidates.iterrows():
            cands_by_farmer.setdefault(int(crow["farmer_row_id"]), []).append(crow.to_dict())
        for clist in cands_by_farmer.values():
            clist.sort(key=lambda d: float(d["score"]), reverse=True)

    decisions: list[dict[str, Any]] = []
    for _, drow in resolved.iterrows():
        f_row_id = int(drow["farmer_row_id"])
        frow = farmer_by_id[f_row_id]
        f_name = str(frow.get("name_raw") or frow.get("name") or "")
        f_size_str = _format_size_str(frow.get("pack_size"), frow.get("unit"))
        status = str(drow["status"])
        reason_codes = list(drow["reason_codes"] or [])

        if status == "MATCHED":
            p_row_id = int(drow["product_row_id"])
            prow = prod_by_id[p_row_id]
            variant_val = _clean_text(prow.get("variant_label")) or _clean_text(prow.get("variant"))
            decisions.append({
                "status": "MATCHED",
                "farmer_row": f_row_id,
                "product_row": p_row_id,
                "farmer_name": f_name,
                "product_name": str(prow.get("name_raw") or prow.get("name") or ""),
                "variant_label": variant_val,
                "item_code": _clean_text(prow.get("item_code")),
                "product_id": _clean_text(prow.get("product_id")),
                "size": _format_size_str(prow.get("size_qty"), prow.get("size_unit")),
                "tier": str(drow["tier"] or "FUZZY"),
                "score": float(drow["score"]),
                "reason_codes": reason_codes,
            })
        elif status == "AMBIGUOUS":
            alts: list[dict[str, Any]] = []
            for col in ("alt_1", "alt_2", "alt_3"):
                parsed = _parse_alt_pid_score(_clean_text(drow.get(col)))
                if parsed is None:
                    continue
                pid, sc = parsed
                prow = prod_by_id.get(pid)
                alts.append({
                    "product_row": pid,
                    "product_name": str(prow.get("name_raw") or prow.get("name") or "") if prow is not None else "",
                    "score": sc,
                })
            decisions.append({
                "status": "AMBIGUOUS",
                "farmer_row": f_row_id,
                "farmer_name": f_name,
                "size": f_size_str,
                "reason_codes": reason_codes,
                "alts": alts,
            })
        else:
            best_name = ""
            best_score: Any = ""
            fcands = cands_by_farmer.get(f_row_id, [])
            rej_info = best_rejected.get(f_row_id)
            top_c = fcands[0] if fcands else None
            if rej_info and (top_c is None or rej_info[1] > float(top_c["score"])):
                rej_pid, rej_sc, _ = rej_info
                prow = prod_by_id.get(rej_pid)
                if prow is not None:
                    best_name = str(prow.get("name_raw") or prow.get("name") or "")
                best_score = round(float(rej_sc), 1)
            elif top_c is not None:
                prow = prod_by_id.get(int(top_c["product_row_id"]))
                if prow is not None:
                    best_name = str(prow.get("name_raw") or prow.get("name") or "")
                best_score = round(float(top_c["score"]), 1)
            decisions.append({
                "status": "UNMATCHED",
                "farmer_row": f_row_id,
                "farmer_name": f_name,
                "size": f_size_str,
                "reason_codes": reason_codes,
                "best_candidate_name": best_name,
                "best_candidate_score": best_score,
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

        decisions = _build_decisions(f_df, p_df, cfg)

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
