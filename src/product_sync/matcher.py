from __future__ import annotations

import math
from typing import Any, Literal

import pandas as pd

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
