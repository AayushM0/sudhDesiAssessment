from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
from scipy.optimize import linear_sum_assignment

from product_sync.config import Config


_RESOLVE_COLUMNS = [
    "farmer_row_id",
    "product_row_id",
    "status",
    "score",
    "margin",
    "tier",
    "reason_codes",
    "alt_1",
    "alt_2",
    "alt_3",
]

_CERTAIN_TIERS = {"ID", "ALIAS", "FINGERPRINT"}


def _clean_str(val: Any) -> str:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return ""
    return str(val).strip()


def _size_key_row(row: pd.Series) -> tuple[float | None, str | None]:
    qty = row.get("size_base_qty")
    unit = row.get("size_base_unit")
    if qty is not None and isinstance(qty, float) and math.isnan(qty):
        qty = None
    if unit is not None and isinstance(unit, float) and math.isnan(unit):
        unit = None
    if qty is not None and unit is not None:
        return (round(float(qty), 9), str(unit))
    return (None, None)


def _is_blank_name_row(row: pd.Series) -> bool:
    flags = row.get("name_flags") or []
    if "NAME_EMPTY" in flags:
        return True
    core = _clean_str(row.get("core"))
    variants = [v for v in (row.get("variants") or []) if _clean_str(v)]
    return not core or not variants


def format_alt(
    product_row_id: int,
    score: float,
    prod_row: pd.Series | None,
) -> str:
    """Format an alternative candidate string with optional item_code and variant_label."""
    if prod_row is None:
        return f"{product_row_id}:{score:.1f}"
    item_code = _clean_str(prod_row.get("item_code"))
    variant_label = _clean_str(prod_row.get("variant_label")) or _clean_str(prod_row.get("variant"))
    if item_code or variant_label:
        return f"{product_row_id}:{score:.1f} [{item_code} | {variant_label}]"
    return f"{product_row_id}:{score:.1f}"


def _format_alts(
    cands: list[dict[str, Any]],
    prod_by_id: dict[int, pd.Series],
    first_pid: int | None = None,
) -> list[str]:
    ordered = list(cands)
    if first_pid is not None:
        first = [c for c in ordered if int(c["product_row_id"]) == first_pid]
        rest = [c for c in ordered if int(c["product_row_id"]) != first_pid]
        ordered = first + rest
    formatted = [
        format_alt(int(c["product_row_id"]), float(c["score"]), prod_by_id.get(int(c["product_row_id"])))
        for c in ordered[:3]
    ]
    while len(formatted) < 3:
        formatted.append("")
    return formatted


def _append_reason(reasons: list[str], code: str | None) -> None:
    if code and code not in reasons:
        reasons.append(code)


def resolve(
    candidates: pd.DataFrame,
    farmer: pd.DataFrame,
    products: pd.DataFrame,
    cfg: Config,
) -> pd.DataFrame:
    """Resolve candidate matches into MATCHED, AMBIGUOUS, or UNMATCHED decisions."""
    if farmer.empty:
        return pd.DataFrame(columns=_RESOLVE_COLUMNS)

    prod_by_id: dict[int, pd.Series] = {int(r["row_id"]): r for _, r in products.iterrows()}
    best_rejected: dict[int, tuple[int, float, str]] = candidates.attrs.get("best_rejected", {})

    # Duplicate farmer row detection
    dup_farmer_ids: set[int] = set()
    if cfg.safety.require_unique_farmer_rows:
        fp_groups: dict[tuple[str, float | None, str | None], list[int]] = {}
        for _, frow in farmer.iterrows():
            fid = int(frow["row_id"])
            fps = frow.get("fingerprints") or []
            fp0 = _clean_str(fps[0]) if fps else ""
            if fp0:
                s_qty, s_unit = _size_key_row(frow)
                fp_groups.setdefault((fp0, s_qty, s_unit), []).append(fid)
        for fids in fp_groups.values():
            if len(fids) > 1:
                dup_farmer_ids.update(fids)

    # Group candidates by farmer_row_id, deduplicating by product_row_id (max score)
    cands_by_farmer: dict[int, list[dict[str, Any]]] = {}
    if not candidates.empty:
        for _, crow in candidates.iterrows():
            fid = int(crow["farmer_row_id"])
            cands_by_farmer.setdefault(fid, []).append(crow.to_dict())
        for fid, clist in cands_by_farmer.items():
            clist.sort(key=lambda d: float(d["score"]), reverse=True)
            seen_pids: set[int] = set()
            deduped: list[dict[str, Any]] = []
            for c in clist:
                pid = int(c["product_row_id"])
                if pid not in seen_pids:
                    seen_pids.add(pid)
                    deduped.append(c)
            cands_by_farmer[fid] = deduped

    records: list[dict[str, Any]] = []
    cands_for_row: dict[int, list[dict[str, Any]]] = {}

    for _, frow in farmer.iterrows():
        fid = int(frow["row_id"])
        if _is_blank_name_row(frow):
            records.append({
                "farmer_row_id": fid,
                "product_row_id": None,
                "status": "UNMATCHED",
                "score": 0.0,
                "margin": 0.0,
                "tier": None,
                "reason_codes": ["NAME_BLANK"],
                "alt_1": "",
                "alt_2": "",
                "alt_3": "",
            })
            continue

        cands = cands_by_farmer.get(fid, [])
        cands_for_row[fid] = cands
        if not cands:
            rej_info = best_rejected.get(fid)
            reason = rej_info[2] if rej_info else "NO_CANDIDATE"
            reasons_no_cand = [reason]
            status_no_cand = "UNMATCHED"
            if fid in dup_farmer_ids:
                _append_reason(reasons_no_cand, "DUPLICATE_FARMER_ROW")
                status_no_cand = "AMBIGUOUS"
            records.append({
                "farmer_row_id": fid,
                "product_row_id": None,
                "status": status_no_cand,
                "score": 0.0,
                "margin": 0.0,
                "tier": None,
                "reason_codes": reasons_no_cand,
                "alt_1": "",
                "alt_2": "",
                "alt_3": "",
            })
            continue

        best = cands[0]
        runner_up = cands[1] if len(cands) > 1 else None
        best_score = float(best["score"])
        margin = best_score - float(runner_up["score"]) if runner_up is not None else best_score
        tier = str(best["tier"])
        reasons: list[str] = []
        status: str

        if tier in {"ID", "ALIAS"}:
            if len(cands) == 1:
                status = "MATCHED"
            else:
                status = "AMBIGUOUS"
                _append_reason(reasons, "DUPLICATE_PRODUCT")
        elif tier == "FINGERPRINT":
            if len(cands) == 1:
                status = "MATCHED"
            else:
                status = "AMBIGUOUS"
                _append_reason(reasons, "DUPLICATE_PRODUCT")
        else:  # FUZZY
            if best.get("gate") != "OK":
                status = "AMBIGUOUS"
                _append_reason(reasons, _clean_str(best.get("gate_reason")) or "SIZE_UNCONFIRMED")
            elif best_score >= cfg.matching.auto_threshold and margin >= cfg.matching.margin:
                status = "MATCHED"
            elif best_score >= cfg.matching.review_threshold:
                status = "AMBIGUOUS"
                _append_reason(reasons, "LOW_MARGIN" if best_score >= cfg.matching.auto_threshold else "LOW_SCORE")
            else:
                status = "UNMATCHED"
                rej_info = best_rejected.get(fid)
                if rej_info and rej_info[1] > best_score:
                    _append_reason(reasons, rej_info[2])
                else:
                    _append_reason(reasons, "BELOW_REVIEW")

            if runner_up is not None:
                p1 = prod_by_id.get(int(best["product_row_id"]))
                p2 = prod_by_id.get(int(runner_up["product_row_id"]))
                if p1 is not None and p2 is not None:
                    fps1 = tuple(p1.get("fingerprints") or [])
                    fps2 = tuple(p2.get("fingerprints") or [])
                    if fps1 and fps1 == fps2 and _size_key_row(p1) == _size_key_row(p2):
                        _append_reason(reasons, "DUPLICATE_PRODUCT")
                        if status == "MATCHED":
                            status = "AMBIGUOUS"

        # Category cap for non-ID/ALIAS
        cat_flag = _clean_str(best.get("cat_flag"))
        if tier not in {"ID", "ALIAS"} and cat_flag:
            _append_reason(reasons, cat_flag)
            if status == "MATCHED":
                status = "AMBIGUOUS"

        # Pack count guard
        if cfg.stock.stock_mode == "packs" and status == "MATCHED":
            packs_val = frow.get("packs")
            if packs_val is None or (isinstance(packs_val, float) and math.isnan(packs_val)):
                status = "AMBIGUOUS"
                _append_reason(reasons, "PACK_SIZE_MISSING")
            elif not bool(frow.get("packs_integral")):
                status = "AMBIGUOUS"
                _append_reason(reasons, "PACK_COUNT_FRACTIONAL")

        # Duplicate farmer guard
        if fid in dup_farmer_ids:
            _append_reason(reasons, "DUPLICATE_FARMER_ROW")
            status = "AMBIGUOUS"

        alts = _format_alts(cands, prod_by_id)
        records.append({
            "farmer_row_id": fid,
            "product_row_id": int(best["product_row_id"]) if status == "MATCHED" else None,
            "status": status,
            "score": best_score,
            "margin": margin,
            "tier": tier,
            "reason_codes": reasons,
            "alt_1": alts[0],
            "alt_2": alts[1],
            "alt_3": alts[2],
        })

    # Conflict / 1-to-1 pass over MATCHED or AMBIGUOUS-with-candidates
    active_indices = [
        idx
        for idx, rec in enumerate(records)
        if rec["status"] in {"MATCHED", "AMBIGUOUS"} and cands_for_row.get(rec["farmer_row_id"])
    ]

    if active_indices:
        # Check if >= 2 certain-tier MATCHED rows collide on the same best product_row_id
        certain_by_pid: dict[int, list[int]] = {}
        matched_by_pid: dict[int, list[int]] = {}
        for idx in active_indices:
            rec = records[idx]
            if rec["status"] == "MATCHED" and rec["product_row_id"] is not None:
                pid = int(rec["product_row_id"])
                matched_by_pid.setdefault(pid, []).append(idx)
                if rec["tier"] in _CERTAIN_TIERS:
                    certain_by_pid.setdefault(pid, []).append(idx)

        colliding_certain_pids = {pid for pid, idxs in certain_by_pid.items() if len(idxs) >= 2}
        for pid in colliding_certain_pids:
            for idx in certain_by_pid[pid]:
                rec = records[idx]
                rec["status"] = "AMBIGUOUS"
                rec["product_row_id"] = None
                _append_reason(rec["reason_codes"], "PRODUCT_CONTESTED")

        # Build cost matrix C for linear_sum_assignment
        unique_pids = sorted({
            int(c["product_row_id"])
            for idx in active_indices
            for c in cands_for_row[records[idx]["farmer_row_id"]]
        })
        pid_to_col = {pid: j for j, pid in enumerate(unique_pids)}
        n_rows = len(active_indices)
        n_prods = len(unique_pids)
        C = np.full((n_rows, n_prods + n_rows), 1e6, dtype=np.float64)

        for r_i, rec_idx in enumerate(active_indices):
            fid = records[rec_idx]["farmer_row_id"]
            match_bonus = 200.0 if records[rec_idx]["status"] == "MATCHED" else 0.0
            for c in cands_for_row[fid]:
                col_j = pid_to_col[int(c["product_row_id"])]
                tier_bonus = 1e-3 if str(c["tier"]) in _CERTAIN_TIERS else 0.0
                C[r_i, col_j] = 100.0 - float(c["score"]) - tier_bonus - match_bonus

        row_ind, col_ind = linear_sum_assignment(C)
        for r_i, c_j in zip(row_ind, col_ind):
            rec_idx = active_indices[r_i]
            rec = records[rec_idx]
            fid = rec["farmer_row_id"]
            cands = cands_for_row[fid]
            best_pid = int(cands[0]["product_row_id"])
            assigned_pid = unique_pids[c_j] if c_j < n_prods and C[r_i, c_j] < 1e5 else None

            if rec["status"] == "MATCHED":
                if assigned_pid is None:
                    rec["status"] = "AMBIGUOUS"
                    rec["product_row_id"] = None
                    _append_reason(rec["reason_codes"], "PRODUCT_CONTESTED")
                elif assigned_pid != best_pid:
                    rec["status"] = "AMBIGUOUS"
                    rec["product_row_id"] = None
                    if len(matched_by_pid.get(best_pid, [])) >= 2:
                        _append_reason(rec["reason_codes"], "PRODUCT_CONTESTED")
                    _append_reason(rec["reason_codes"], "REASSIGNED")
                    alts = _format_alts(cands, prod_by_id, first_pid=assigned_pid)
                    rec["alt_1"], rec["alt_2"], rec["alt_3"] = alts

    out = pd.DataFrame(records, columns=_RESOLVE_COLUMNS)
    # Ensure product_row_id keeps None/int without float NaN coercion
    out["product_row_id"] = pd.Series(
        [r["product_row_id"] for r in records], index=out.index, dtype=object
    )

    matched_cnt = int((out["status"] == "MATCHED").sum())
    ambiguous_cnt = int((out["status"] == "AMBIGUOUS").sum())
    unmatched_cnt = int((out["status"] == "UNMATCHED").sum())
    if len(out) != len(farmer) or (matched_cnt + ambiguous_cnt + unmatched_cnt) != len(farmer):
        raise RuntimeError(
            f"Reconciliation failed: decisions={len(out)}, "
            f"counts=({matched_cnt}, {ambiguous_cnt}, {unmatched_cnt}), farmer={len(farmer)}"
        )

    return out
