from __future__ import annotations

import argparse
import csv
import logging
import math
import pickle
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl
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
    clean_str as _clean_text,
)
from product_sync.reporter import EMPTY_CHANGELOG_COLUMNS, write_report
from product_sync.resolver import resolve
from product_sync.updater import apply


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


def _format_decisions(
    candidates: pd.DataFrame,
    resolved: pd.DataFrame,
    farmer_df: pd.DataFrame,
    products_df: pd.DataFrame,
) -> list[dict[str, Any]]:
    """Format resolved matches into decision dicts for updater/reporter."""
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


def _build_decisions(
    farmer_df: pd.DataFrame,
    products_df: pd.DataFrame,
    cfg: Config,
) -> list[dict[str, Any]]:
    """Run matcher.build_candidates -> resolver.resolve and format decisions for updater/reporter."""
    aliases_path = Path(cfg.paths.aliases)
    candidates = build_candidates(products_df, farmer_df, aliases_path, cfg)
    resolved = resolve(candidates, farmer_df, products_df, cfg)
    return _format_decisions(candidates, resolved, farmer_df, products_df)


_STAGE_PKLS: dict[str, tuple[str, ...]] = {
    "load": ("load_products.pkl", "load_farmer.pkl"),
    "clean": ("clean_products.pkl", "clean_farmer.pkl", "clean_issues.pkl"),
    "attributes": ("attributes_products.pkl", "attributes_farmer.pkl"),
    "match": ("match.pkl",),
    "resolve": ("resolve.pkl",),
    "update": ("update.pkl",),
    "report": (),
}


def _invalidate_downstream_stages(work_dir: Path, stage: str) -> None:
    idx = _STAGES.index(stage)
    for downstream in _STAGES[idx + 1:]:
        for pkl_name in _STAGE_PKLS[downstream]:
            p = work_dir / pkl_name
            if p.is_file():
                p.unlink()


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


_STAGES = ("load", "clean", "attributes", "match", "resolve", "update", "report")


def _save_pickle(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        pickle.dump(obj, fh)


def _load_pickle(path: Path) -> Any:
    with path.open("rb") as fh:
        return pickle.load(fh)


def _build_summary(
    args: argparse.Namespace,
    cfg: Config,
    p_loaded: Any,
    f_loaded: Any,
    f_df: pd.DataFrame,
    decisions: list[dict[str, Any]],
    result: Any,
) -> dict[str, Any]:
    matched = sum(1 for d in decisions if d["status"] == "MATCHED")
    ambiguous = sum(1 for d in decisions if d["status"] == "AMBIGUOUS")
    unmatched = sum(1 for d in decisions if d["status"] == "UNMATCHED")
    skipped = sum(
        1 for d in decisions
        if d["status"] == "UNMATCHED" and "NAME_BLANK" in (d.get("reason_codes") or [])
    )
    total = len(f_df)
    pct_auto = round(100.0 * matched / total, 1) if total > 0 else 0.0
    pres_warnings = [w for w in result.warnings if "PRESERVATION_WARNING" in w]

    summary: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "products_file": Path(args.products).name,
        "products_sha256": p_loaded.path_sha256,
        "products_format": p_loaded.fmt,
        "farmer_file": Path(args.farmer).name,
        "farmer_sha256": f_loaded.path_sha256,
        "farmer_format": f_loaded.fmt,
        "auto_threshold": cfg.matching.auto_threshold,
        "review_threshold": cfg.matching.review_threshold,
        "margin": cfg.matching.margin,
        "stock_mode": cfg.stock.stock_mode,
        "farmer_rows": total,
        "matched": matched,
        "ambiguous": ambiguous,
        "unmatched": unmatched,
        "skipped": skipped,
        "pct_auto_resolved": pct_auto,
        "verified_cells": result.verified_cells,
        "verification_result": "PASSED",
        "dropped_parts": result.dropped_parts,
        "already_applied_would_block": result.already_applied_would_block,
        "dry_run": bool(args.dry_run),
    }
    if pres_warnings:
        summary["PRESERVATION_WARNING"] = "; ".join(pres_warnings)
    return summary


def _cmd_run_staged(args: argparse.Namespace, cfg: Config, out_dir: Path) -> int:
    """Execute a single pipeline stage, reading/writing artifacts in cfg.paths.work_dir."""
    stage = args.stage
    work_dir = Path(cfg.paths.work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    def _ensure_load() -> tuple[Any, Any]:
        p_pkl = work_dir / "load_products.pkl"
        f_pkl = work_dir / "load_farmer.pkl"
        if stage != "load" and p_pkl.is_file() and f_pkl.is_file():
            return _load_pickle(p_pkl), _load_pickle(f_pkl)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            p_prep = prepare_workbook(Path(args.products), tmp_dir)
            f_prep = prepare_workbook(Path(args.farmer), tmp_dir)
            p_loaded = load_sheet(p_prep, cfg.files.products_sheet, cfg, "products")
            f_loaded = load_sheet(f_prep, cfg.files.farmer_sheet, cfg, "farmer")
            persisted_p = work_dir / f"products_working{p_loaded.working_path.suffix}"
            shutil.copy2(p_loaded.working_path, persisted_p)
            p_loaded.working_path = persisted_p
        _save_pickle(p_pkl, p_loaded)
        _save_pickle(f_pkl, f_loaded)
        f_loaded.df.to_csv(work_dir / "load.csv", index=False)
        return p_loaded, f_loaded

    def _ensure_clean() -> tuple[Any, Any, pd.DataFrame, pd.DataFrame, list[Any]]:
        p_loaded, f_loaded = _ensure_load()
        cp_pkl = work_dir / "clean_products.pkl"
        cf_pkl = work_dir / "clean_farmer.pkl"
        ci_pkl = work_dir / "clean_issues.pkl"
        if stage != "clean" and cp_pkl.is_file() and cf_pkl.is_file() and ci_pkl.is_file():
            return p_loaded, f_loaded, _load_pickle(cp_pkl), _load_pickle(cf_pkl), _load_pickle(ci_pkl)
        p_df, p_issues = clean(p_loaded, "products", cfg)
        f_df, f_issues = clean(f_loaded, "farmer", cfg)
        issues = [*p_issues, *f_issues]
        _save_pickle(cp_pkl, p_df)
        _save_pickle(cf_pkl, f_df)
        _save_pickle(ci_pkl, issues)
        f_df.to_csv(work_dir / "clean.csv", index=False)
        return p_loaded, f_loaded, p_df, f_df, issues

    def _ensure_attributes() -> tuple[Any, Any, pd.DataFrame, pd.DataFrame, list[Any]]:
        p_loaded, f_loaded, p_df, f_df, issues = _ensure_clean()
        ap_pkl = work_dir / "attributes_products.pkl"
        af_pkl = work_dir / "attributes_farmer.pkl"
        if stage != "attributes" and ap_pkl.is_file() and af_pkl.is_file():
            return p_loaded, f_loaded, _load_pickle(ap_pkl), _load_pickle(af_pkl), issues
        p_df = add_attributes(p_df, "products", cfg)
        f_df = add_attributes(f_df, "farmer", cfg)
        _save_pickle(ap_pkl, p_df)
        _save_pickle(af_pkl, f_df)
        f_df.to_csv(work_dir / "attributes.csv", index=False)
        return p_loaded, f_loaded, p_df, f_df, issues

    def _ensure_match() -> tuple[Any, Any, pd.DataFrame, pd.DataFrame, list[Any], pd.DataFrame]:
        p_loaded, f_loaded, p_df, f_df, issues = _ensure_attributes()
        m_pkl = work_dir / "match.pkl"
        if stage != "match" and m_pkl.is_file():
            return p_loaded, f_loaded, p_df, f_df, issues, _load_pickle(m_pkl)
        candidates = build_candidates(p_df, f_df, Path(cfg.paths.aliases), cfg)
        _save_pickle(m_pkl, candidates)
        candidates.to_csv(work_dir / "match.csv", index=False)
        return p_loaded, f_loaded, p_df, f_df, issues, candidates

    def _ensure_resolve() -> tuple[Any, Any, pd.DataFrame, pd.DataFrame, list[Any], list[dict[str, Any]]]:
        p_loaded, f_loaded, p_df, f_df, issues, candidates = _ensure_match()
        r_pkl = work_dir / "resolve.pkl"
        if stage != "resolve" and r_pkl.is_file():
            return p_loaded, f_loaded, p_df, f_df, issues, _load_pickle(r_pkl)
        resolved = resolve(candidates, f_df, p_df, cfg)
        decisions = _format_decisions(candidates, resolved, f_df, p_df)
        _save_pickle(r_pkl, decisions)
        pd.DataFrame(decisions).to_csv(work_dir / "resolve.csv", index=False)
        return p_loaded, f_loaded, p_df, f_df, issues, decisions

    def _ensure_update() -> tuple[Any, Any, pd.DataFrame, pd.DataFrame, list[Any], list[dict[str, Any]], Any]:
        p_loaded, f_loaded, p_df, f_df, issues, decisions = _ensure_resolve()
        u_pkl = work_dir / "update.pkl"
        if stage != "update" and u_pkl.is_file():
            return p_loaded, f_loaded, p_df, f_df, issues, decisions, _load_pickle(u_pkl)
        updated_path = out_dir / "updated_products.xlsx"
        result = apply(
            decisions, f_df, p_loaded, updated_path, cfg,
            force=bool(args.force), dry_run=bool(args.dry_run),
            farmer_sha256=f_loaded.path_sha256,
        )
        for w in result.warnings:
            logging.warning("%s", w)
        _save_pickle(u_pkl, result)
        cl_df = pd.DataFrame(result.change_log) if result.change_log else pd.DataFrame(columns=EMPTY_CHANGELOG_COLUMNS)
        cl_df.to_csv(work_dir / "update.csv", index=False)
        return p_loaded, f_loaded, p_df, f_df, issues, decisions, result

    if stage == "load":
        _ensure_load()
    elif stage == "clean":
        _ensure_clean()
    elif stage == "attributes":
        _ensure_attributes()
    elif stage == "match":
        _ensure_match()
    elif stage == "resolve":
        _ensure_resolve()
    elif stage == "update":
        _ensure_update()
    elif stage == "report":
        p_loaded, f_loaded, p_df, f_df, issues, decisions, result = _ensure_update()
        all_issues = [*issues, *result.issues]
        summary = _build_summary(args, cfg, p_loaded, f_loaded, f_df, decisions, result)
        write_report(out_dir / "report.xlsx", decisions, result.change_log, all_issues, f_df, p_df, summary)
        pd.DataFrame([summary]).to_csv(work_dir / "report.csv", index=False)

    _invalidate_downstream_stages(work_dir, stage)
    logging.info("Stage %r complete", stage)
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

    if getattr(args, "stage", None):
        return _cmd_run_staged(args, cfg, out_dir)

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

    for w in result.warnings:
        logging.warning("%s", w)

    all_issues = [*p_issues, *f_issues, *result.issues]
    summary = _build_summary(args, cfg, p_loaded, f_loaded, f_df, decisions, result)

    report_path = out_dir / "report.xlsx"
    write_report(report_path, decisions, result.change_log, all_issues, f_df, p_df, summary)

    logging.info(
        "Sync complete: matched=%d ambiguous=%d unmatched=%d verified_cells=%d",
        summary["matched"],
        summary["ambiguous"],
        summary["unmatched"],
        result.verified_cells,
    )
    return EXIT_OK


def _parse_int_choice(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val) if not math.isnan(val) and val.is_integer() else None
    s = str(val).strip()
    if not s:
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return int(f) if f.is_integer() else None


def _cmd_learn(args: argparse.Namespace) -> int:
    report_path = Path(args.report)
    if not report_path.is_file():
        raise InputError(f"Report workbook not found: {report_path}")

    if args.aliases:
        aliases_path = Path(args.aliases)
    else:
        cfg_path = Path(args.config)
        aliases_path = Path(load_config(cfg_path).paths.aliases) if cfg_path.is_file() else Path("aliases.csv")

    wb = openpyxl.load_workbook(report_path, data_only=True)
    try:
        if "Ambiguous" not in wb.sheetnames:
            raise InputError(f"Missing 'Ambiguous' sheet in {report_path}")
        ws = wb["Ambiguous"]
        headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
        col_map = {str(h): idx for idx, h in enumerate(headers) if h is not None}
        required = ("farmer_name", "Reviewer choice (product row)")
        for req in required:
            if req not in col_map:
                raise InputError(f"Missing column {req!r} in Ambiguous sheet")

        extracted: list[tuple[str, str]] = []
        for r_idx in range(2, ws.max_row + 1):
            row_vals = [ws.cell(row=r_idx, column=c).value for c in range(1, ws.max_column + 1)]
            choice_raw = row_vals[col_map["Reviewer choice (product row)"]]
            if choice_raw is None or not str(choice_raw).strip():
                continue
            farmer_name = _clean_text(row_vals[col_map["farmer_name"]])
            if not farmer_name:
                continue

            chosen_pid = _parse_int_choice(choice_raw)
            chosen_name = ""
            if chosen_pid is not None:
                for i in (1, 2, 3):
                    r_col = col_map.get(f"alt{i}_row")
                    n_col = col_map.get(f"alt{i}_name")
                    if r_col is not None and n_col is not None:
                        cand_pid = _parse_int_choice(row_vals[r_col])
                        if cand_pid == chosen_pid:
                            chosen_name = _clean_text(row_vals[n_col])
                            break
            else:
                chosen_name = _clean_text(choice_raw)

            if chosen_name:
                extracted.append((farmer_name, chosen_name))
            else:
                logging.warning("Row %d: could not resolve product name for choice %r", r_idx, choice_raw)
    finally:
        wb.close()

    seen: set[tuple[str, str]] = set()
    existing_nonempty = aliases_path.is_file() and aliases_path.stat().st_size > 0
    if existing_nonempty:
        with aliases_path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                fn = (row.get("farmer_name") or "").strip().casefold()
                pn = (row.get("product_name") or "").strip().casefold()
                if fn and pn:
                    seen.add((fn, pn))

    to_add: list[tuple[str, str]] = []
    for fn, pn in extracted:
        key = (fn.casefold(), pn.casefold())
        if key not in seen:
            seen.add(key)
            to_add.append((fn, pn))

    aliases_path.parent.mkdir(parents=True, exist_ok=True)
    needs_leading_newline = False
    if existing_nonempty and to_add:
        raw_bytes = aliases_path.read_bytes()
        needs_leading_newline = bool(raw_bytes) and not raw_bytes.endswith((b"\n", b"\r"))
    mode = "a" if existing_nonempty else "w"
    with aliases_path.open(mode, encoding="utf-8", newline="") as fh:
        if needs_leading_newline:
            fh.write("\n")
        writer = csv.writer(fh)
        if not existing_nonempty:
            writer.writerow(["farmer_name", "product_name"])
        for fn, pn in to_add:
            writer.writerow([fn, pn])

    print(f"Added {len(to_add)} alias(es) to {aliases_path}")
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
    p_run.add_argument("--stage", choices=_STAGES, default=None, help="Run a single pipeline stage")
    p_run.add_argument("--verbose", action="store_true", help="Enable debug logging")

    p_learn = sub.add_parser("learn", help="Ingest reviewer choices from report.xlsx into aliases.csv")
    p_learn.add_argument("--report", required=True, help="Path to reviewed report.xlsx")
    p_learn.add_argument("--aliases", default=None, help="Path to aliases.csv")
    p_learn.add_argument("--config", default="config.yaml", help="Path to config.yaml")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "learn":
            return _cmd_learn(args)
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
