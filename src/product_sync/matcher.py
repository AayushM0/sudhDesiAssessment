from __future__ import annotations

import math
from typing import Literal

from product_sync.config import Config
from product_sync.models import Size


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
