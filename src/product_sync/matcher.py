from __future__ import annotations

import csv
import logging
import math
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from rapidfuzz import fuzz as rf_fuzz
from sklearn.feature_extraction.text import TfidfVectorizer

from product_sync.attributes import build_name_parts
from product_sync.config import Config
from product_sync.models import Size


_TIER1_COLUMNS = [
    "farmer_row_id",
    "product_row_id",
    "tier",
    "tfidf",
    "fuzz",
    "score",
    "gate",
    "gate_reason",
    "rank",
    "rejected_reason",
]


def row_to_size(row: pd.Series | dict[str, Any]) -> Size:
    """Reconstruct a Size from DataFrame row attributes."""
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


def _has_size(s: Size) -> bool:
    return s.base_qty is not None and s.base_unit is not None


def _is_soft_kind_pair(k1: str | None, k2: str | None, cfg: Config) -> bool:
    if k1 is None or k2 is None:
        return False
    if k1 == "count" and k2 == "count":
        return True
    pair = {k1, k2}
    return any(set(p) == pair for p in cfg.soft_kind_pairs)


def gate(
    f_size: Size,
    p_size: Size,
    cfg: Config,
) -> tuple[Literal["OK", "PARTIAL", "REJECTED"], str | None]:
    """Evaluate the unit-kind and size safety gate between farmer and product sizes."""
    if f_size.flag in {"MULTI_QTY", "SIZE_CONFLICT"} or p_size.flag in {"MULTI_QTY", "SIZE_CONFLICT"}:
        return "PARTIAL", "SIZE_CONFLICT"

    f_has = _has_size(f_size)
    p_has = _has_size(p_size)

    if f_has and p_has:
        assert f_size.base_qty is not None and p_size.base_qty is not None
        if f_size.base_unit == p_size.base_unit:
            if math.isclose(f_size.base_qty, p_size.base_qty, rel_tol=1e-9):
                return "OK", None
            return "REJECTED", "SIZE_MISMATCH"
        if _is_soft_kind_pair(f_size.kind, p_size.kind, cfg):
            return "PARTIAL", "UNIT_KIND_SOFT"
        return "REJECTED", "UNIT_FAMILY_MISMATCH"

    if f_has != p_has:
        if cfg.matching.size_policy == "cap_ambiguous":
            return "PARTIAL", "SIZE_UNCONFIRMED"
        return "OK", None

    return "OK", None


def _size_key(size: Size) -> tuple[float | None, str | None]:
    if size.base_qty is not None and size.base_unit is not None:
        return (round(float(size.base_qty), 9), size.base_unit)
    return (None, None)


def match_tier1_fingerprint(
    products: pd.DataFrame,
    farmer: pd.DataFrame,
    cfg: Config,
) -> pd.DataFrame:
    """Match farmer rows to product rows by exact variant fingerprint and equal/absent size."""
    prod_index: dict[tuple[str, float | None, str | None], list[tuple[int, Size]]] = {}
    for _, prow in products.iterrows():
        p_row_id = int(prow["row_id"])
        p_size = row_to_size(prow)
        p_qty, p_unit = _size_key(p_size)
        fps = prow.get("fingerprints") or []
        for fp in fps:
            if fp:
                prod_index.setdefault((str(fp), p_qty, p_unit), []).append((p_row_id, p_size))

    rows: list[dict[str, Any]] = []
    seen_pairs: set[tuple[int, int]] = set()
    for _, frow in farmer.iterrows():
        f_row_id = int(frow["row_id"])
        f_size = row_to_size(frow)
        f_qty, f_unit = _size_key(f_size)
        fps = frow.get("fingerprints") or []
        for fp in fps:
            if not fp:
                continue
            for p_row_id, p_size in prod_index.get((str(fp), f_qty, f_unit), []):
                pair = (f_row_id, p_row_id)
                if pair in seen_pairs:
                    continue
                g_status, g_reason = gate(f_size, p_size, cfg)
                if g_status == "OK" and g_reason is None:
                    seen_pairs.add(pair)
                    rows.append({
                        "farmer_row_id": f_row_id,
                        "product_row_id": p_row_id,
                        "tier": "FINGERPRINT",
                        "tfidf": 1.0,
                        "fuzz": 100.0,
                        "score": 100.0,
                        "gate": "OK",
                        "gate_reason": None,
                        "rank": 1,
                        "rejected_reason": None,
                    })

    if not rows:
        return pd.DataFrame(columns=_TIER1_COLUMNS)
    return pd.DataFrame(rows, columns=_TIER1_COLUMNS)


_CANDIDATE_COLUMNS = [
    "farmer_row_id",
    "product_row_id",
    "tier",
    "tfidf",
    "fuzz",
    "score",
    "gate",
    "gate_reason",
    "cat_flag",
    "rank",
    "rejected_reason",
]


def _clean_cat(val: Any) -> str:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return ""
    return str(val).strip()


def category_flag(farmer_cat: Any, product_cat: Any, cfg: Config) -> str | None:
    """Return CATEGORY_REVIEW_ONLY, CATEGORY_MISMATCH, or None for a category pair."""
    p_cat = _clean_cat(product_cat)
    f_cat = _clean_cat(farmer_cat)
    review_only = {c.strip() for c in cfg.category.review_only_categories}
    if p_cat and p_cat in review_only:
        return "CATEGORY_REVIEW_ONLY"
    if cfg.category.category_map and f_cat in cfg.category.category_map:
        if p_cat not in cfg.category.category_map[f_cat]:
            return "CATEGORY_MISMATCH"
    return None


def _is_blank_name_row(row: pd.Series) -> bool:
    flags = row.get("name_flags") or []
    if "NAME_EMPTY" in flags:
        return True
    core = str(row.get("core") or "").strip()
    variants = [v for v in (row.get("variants") or []) if str(v).strip()]
    return not core or not variants


def _fuzzy_score(fuzz_val: float, tfidf_val: float, cfg: Config) -> float:
    return 100.0 * (cfg.matching.blend_fuzz * (fuzz_val / 100.0) + cfg.matching.blend_tfidf * tfidf_val)


def _iter_farmer_term_chunks(
    f_terms: list[tuple[int, str]],
    chunk_size: int = 1000,
) -> list[list[tuple[int, str]]]:
    """Group (farmer_row_id, term) pairs into chunks without splitting a farmer_row_id."""
    chunks: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    last_fid: int | None = None
    for fid, term in f_terms:
        if len(current) >= chunk_size and fid != last_fid:
            chunks.append(current)
            current = []
        current.append((fid, term))
        last_fid = fid
    if current:
        chunks.append(current)
    return chunks


def _norm_id(val: Any) -> str:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return ""
    return str(val).strip().casefold()


def _match_tier0_id(
    products: pd.DataFrame,
    farmer: pd.DataFrame,
    prod_cat_by_id: dict[int, Any],
    farm_cat_by_id: dict[int, Any],
    cfg: Config,
) -> list[dict[str, Any]]:
    """Match farmer rows to product rows by exact normalized non-blank `id`."""
    if "id" not in products.columns or "id" not in farmer.columns:
        return []

    prod_by_ext_id: dict[str, list[int]] = {}
    for _, prow in products.iterrows():
        key = _norm_id(prow.get("id"))
        if key:
            prod_by_ext_id.setdefault(key, []).append(int(prow["row_id"]))
    if not prod_by_ext_id:
        return []

    rows: list[dict[str, Any]] = []
    for _, frow in farmer.iterrows():
        key = _norm_id(frow.get("id"))
        if not key or key not in prod_by_ext_id:
            continue
        fid = int(frow["row_id"])
        for rank_idx, pid in enumerate(prod_by_ext_id[key], start=1):
            rows.append({
                "farmer_row_id": fid,
                "product_row_id": pid,
                "tier": "ID",
                "tfidf": 1.0,
                "fuzz": 100.0,
                "score": 100.0,
                "gate": "OK",
                "gate_reason": None,
                "cat_flag": category_flag(farm_cat_by_id.get(fid), prod_cat_by_id.get(pid), cfg),
                "rank": rank_idx,
                "rejected_reason": None,
            })
    return rows


def _load_alias_map(aliases_path: Path | None, cfg: Config) -> dict[str, list[str]]:
    """Load farmer_fp -> list[product_fp] from aliases.csv, returning {} if missing/empty."""
    if aliases_path is None:
        return {}
    path = Path(aliases_path)
    if not path.is_file() or path.stat().st_size == 0:
        return {}

    alias_map: dict[str, list[str]] = {}
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or "farmer_name" not in reader.fieldnames or "product_name" not in reader.fieldnames:
            return {}
        for row in reader:
            f_raw = (row.get("farmer_name") or "").strip()
            p_raw = (row.get("product_name") or "").strip()
            if not f_raw or not p_raw:
                continue
            f_parts = build_name_parts(f_raw, cfg)
            p_parts = build_name_parts(p_raw, cfg)
            for f_fp in f_parts.fingerprints:
                if not f_fp:
                    continue
                targets = alias_map.setdefault(f_fp, [])
                for p_fp in p_parts.fingerprints:
                    if p_fp and p_fp not in targets:
                        targets.append(p_fp)
    return alias_map


def _match_tier2_alias(
    products: pd.DataFrame,
    farmer: pd.DataFrame,
    aliases_path: Path | None,
    matched_farmer_ids: set[int],
    prod_cat_by_id: dict[int, Any],
    farm_cat_by_id: dict[int, Any],
    prod_size_by_id: dict[int, Size],
    farm_size_by_id: dict[int, Size],
    cfg: Config,
) -> list[dict[str, Any]]:
    """Match remaining farmer rows via aliases.csv fingerprints."""
    alias_map = _load_alias_map(aliases_path, cfg)
    if not alias_map:
        return []

    prod_by_fp: dict[str, list[int]] = {}
    for _, prow in products.iterrows():
        pid = int(prow["row_id"])
        for fp in prow.get("fingerprints") or []:
            if fp:
                pids = prod_by_fp.setdefault(str(fp), [])
                if pid not in pids:
                    pids.append(pid)

    cap = float(cfg.matching.alias_score_cap)
    rows: list[dict[str, Any]] = []
    for _, frow in farmer.iterrows():
        fid = int(frow["row_id"])
        if fid in matched_farmer_ids or _is_blank_name_row(frow):
            continue
        matched_pids: list[int] = []
        for f_fp in frow.get("fingerprints") or []:
            for p_fp in alias_map.get(str(f_fp), []):
                for pid in prod_by_fp.get(p_fp, []):
                    if pid not in matched_pids:
                        matched_pids.append(pid)
        if not matched_pids:
            continue

        f_size = farm_size_by_id[fid]
        for rank_idx, pid in enumerate(matched_pids, start=1):
            g_status, _ = gate(f_size, prod_size_by_id[pid], cfg)
            gate_reason: str | None = None
            if g_status == "REJECTED":
                logging.warning("ALIAS_GATE_OVERRIDE: farmer_row=%d product_row=%d", fid, pid)
                gate_reason = "ALIAS_GATE_OVERRIDE"
            rows.append({
                "farmer_row_id": fid,
                "product_row_id": pid,
                "tier": "ALIAS",
                "tfidf": 1.0,
                "fuzz": cap,
                "score": cap,
                "gate": "OK",
                "gate_reason": gate_reason,
                "cat_flag": category_flag(farm_cat_by_id.get(fid), prod_cat_by_id.get(pid), cfg),
                "rank": rank_idx,
                "rejected_reason": None,
            })
    return rows


def build_candidates(
    products: pd.DataFrame,
    farmer: pd.DataFrame,
    aliases_path: Path | None,
    cfg: Config,
) -> pd.DataFrame:
    """Build Tier 0 (ID), Tier 1 (FINGERPRINT), Tier 2 (ALIAS), and Tier 3 (FUZZY) candidates."""
    if farmer.empty or products.empty:
        empty = pd.DataFrame(columns=_CANDIDATE_COLUMNS)
        empty.attrs["best_rejected"] = {}
        return empty

    prod_cat_by_id = {int(r["row_id"]): r.get("category") for _, r in products.iterrows()}
    farm_cat_by_id = {int(r["row_id"]): r.get("category") for _, r in farmer.iterrows()}
    prod_size_by_id = {int(r["row_id"]): row_to_size(r) for _, r in products.iterrows()}
    farm_size_by_id = {int(r["row_id"]): row_to_size(r) for _, r in farmer.iterrows()}

    all_rows: list[dict[str, Any]] = []
    matched_farmer_ids: set[int] = set()

    # Tier 0: ID
    for row_dict in _match_tier0_id(products, farmer, prod_cat_by_id, farm_cat_by_id, cfg):
        matched_farmer_ids.add(int(row_dict["farmer_row_id"]))
        all_rows.append(row_dict)

    # Tier 1: FINGERPRINT on remaining rows
    rem_farmer = farmer[~farmer["row_id"].isin(matched_farmer_ids)] if matched_farmer_ids else farmer
    tier1_df = match_tier1_fingerprint(products, rem_farmer, cfg)
    for _, trow in tier1_df.iterrows():
        fid = int(trow["farmer_row_id"])
        pid = int(trow["product_row_id"])
        matched_farmer_ids.add(fid)
        row_dict = trow.to_dict()
        row_dict["cat_flag"] = category_flag(farm_cat_by_id.get(fid), prod_cat_by_id.get(pid), cfg)
        all_rows.append(row_dict)

    # Tier 2: ALIAS on remaining rows
    for row_dict in _match_tier2_alias(
        products, farmer, aliases_path, matched_farmer_ids,
        prod_cat_by_id, farm_cat_by_id, prod_size_by_id, farm_size_by_id, cfg,
    ):
        matched_farmer_ids.add(int(row_dict["farmer_row_id"]))
        all_rows.append(row_dict)

    # Tier 3 FUZZY for remaining non-blank farmer rows
    p_terms: list[tuple[int, str]] = []
    for _, prow in products.iterrows():
        pid = int(prow["row_id"])
        for v in prow.get("variants") or []:
            vs = str(v).strip()
            if vs:
                p_terms.append((pid, vs))

    f_terms: list[tuple[int, str]] = []
    for _, frow in farmer.iterrows():
        fid = int(frow["row_id"])
        if fid in matched_farmer_ids or _is_blank_name_row(frow):
            continue
        for v in frow.get("variants") or []:
            vs = str(v).strip()
            if vs:
                f_terms.append((fid, vs))

    best_rejected: dict[int, tuple[int, float, str]] = {}

    if p_terms and f_terms:
        vectorizer = TfidfVectorizer(
            analyzer=cfg.matching.tfidf.analyzer,
            ngram_range=tuple(cfg.matching.tfidf.ngram),
            sublinear_tf=True,
        )
        try:
            vectorizer.fit([t for _, t in f_terms] + [t for _, t in p_terms])
            has_vocab = True
        except ValueError:
            has_vocab = False

        if has_vocab:
            Xp = vectorizer.transform([t for _, t in p_terms])
            p_term_pids = [pid for pid, _ in p_terms]
            p_term_strs = [t for _, t in p_terms]

            p_cols_by_pid: dict[int, list[int]] = {}
            for col_idx, pid in enumerate(p_term_pids):
                p_cols_by_pid.setdefault(pid, []).append(col_idx)
            distinct_pids = list(p_cols_by_pid.keys())

            for chunk in _iter_farmer_term_chunks(f_terms, chunk_size=1000):
                Xf_chunk = vectorizer.transform([t for _, t in chunk])
                S = (Xf_chunk @ Xp.T).toarray().astype(np.float32)

                # Group row indices in this chunk by farmer_row_id
                f_rows_by_fid: dict[int, list[tuple[int, str]]] = {}
                for local_idx, (fid, f_term) in enumerate(chunk):
                    f_rows_by_fid.setdefault(fid, []).append((local_idx, f_term))

                for fid, f_entries in f_rows_by_fid.items():
                    f_size = farm_size_by_id[fid]
                    f_local_indices = [idx for idx, _ in f_entries]
                    sub_S = S[f_local_indices, :]

                    gate_by_pid: dict[int, tuple[str, str | None]] = {}
                    rej_cols: list[int] = []
                    best_rej_raw: tuple[float, int, str, str, str] | None = None

                    for pid in distinct_pids:
                        g_res, g_reason = gate(f_size, prod_size_by_id[pid], cfg)
                        gate_by_pid[pid] = (g_res, g_reason)
                        if g_res == "REJECTED":
                            cols = p_cols_by_pid[pid]
                            rej_cols.extend(cols)
                            block = sub_S[:, cols]
                            max_val = float(block.max())
                            if max_val > 0 and (best_rej_raw is None or max_val > best_rej_raw[0]):
                                r_i, c_j = np.unravel_index(int(np.argmax(block)), block.shape)
                                best_rej_raw = (
                                    max_val,
                                    pid,
                                    f_entries[r_i][1],
                                    p_term_strs[cols[c_j]],
                                    g_reason or "SIZE_MISMATCH",
                                )

                    if best_rej_raw is not None:
                        raw_s, rej_pid, rej_ft, rej_pt, rej_reason = best_rej_raw
                        rej_fuzz = float(rf_fuzz.token_sort_ratio(rej_ft, rej_pt))
                        rej_score = _fuzzy_score(rej_fuzz, raw_s, cfg)
                        prev = best_rejected.get(fid)
                        if prev is None or rej_score > prev[1]:
                            best_rejected[fid] = (rej_pid, rej_score, rej_reason)

                    if rej_cols:
                        sub_S[:, rej_cols] = -1.0

                    # Reduce to product level: max cosine > 0 per product_row_id
                    prod_best: list[tuple[float, int, str, str]] = []
                    for pid in distinct_pids:
                        if gate_by_pid[pid][0] == "REJECTED":
                            continue
                        cols = p_cols_by_pid[pid]
                        block = sub_S[:, cols]
                        max_val = float(block.max())
                        if max_val > 0:
                            r_i, c_j = np.unravel_index(int(np.argmax(block)), block.shape)
                            prod_best.append((max_val, pid, f_entries[r_i][1], p_term_strs[cols[c_j]]))

                    prod_best.sort(key=lambda x: x[0], reverse=True)
                    top_cands = prod_best[: cfg.matching.top_k]

                    scored: list[dict[str, Any]] = []
                    for tfidf_val, pid, best_ft, best_pt in top_cands:
                        fuzz_val = float(rf_fuzz.token_sort_ratio(best_ft, best_pt))
                        score_val = _fuzzy_score(fuzz_val, tfidf_val, cfg)
                        g_res, g_reason = gate_by_pid[pid]
                        scored.append({
                            "farmer_row_id": fid,
                            "product_row_id": pid,
                            "tier": "FUZZY",
                            "tfidf": float(tfidf_val),
                            "fuzz": fuzz_val,
                            "score": score_val,
                            "gate": g_res,
                            "gate_reason": g_reason,
                            "cat_flag": category_flag(farm_cat_by_id.get(fid), prod_cat_by_id.get(pid), cfg),
                            "rank": 0,
                            "rejected_reason": None,
                        })

                    scored.sort(key=lambda d: d["score"], reverse=True)
                    for rank_idx, item in enumerate(scored, start=1):
                        item["rank"] = rank_idx
                        all_rows.append(item)

    if not all_rows:
        out = pd.DataFrame(columns=_CANDIDATE_COLUMNS)
    else:
        out = pd.DataFrame(all_rows, columns=_CANDIDATE_COLUMNS)
    out.attrs["best_rejected"] = best_rejected
    return out
