from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from product_sync.config import load_config
from product_sync.matcher import gate
from product_sync.models import Size


REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def _cfg():
    return load_config(REPO_CONFIG)


def test_gate_conflict_and_multi_qty_flags():
    cfg = _cfg()
    s_ok = Size(250.0, "g", "mass", "structured", None)
    s_multi = Size(None, None, None, "name", "MULTI_QTY")
    s_conflict = Size(None, None, None, "structured", "SIZE_CONFLICT")

    assert gate(s_multi, s_ok, cfg) == ("PARTIAL", "SIZE_CONFLICT")
    assert gate(s_ok, s_conflict, cfg) == ("PARTIAL", "SIZE_CONFLICT")


def test_gate_same_unit_equal_and_mismatch():
    cfg = _cfg()
    s_250 = Size(250.0, "g", "mass", "structured", None)
    s_250_name = Size(250.0, "g", "mass", "name", None)
    s_500 = Size(500.0, "g", "mass", "structured", None)

    assert gate(s_250, s_250_name, cfg) == ("OK", None)
    assert gate(s_250, s_500, cfg) == ("REJECTED", "SIZE_MISMATCH")


def test_gate_unit_family_mismatch_and_soft_kind_pairs():
    cfg = _cfg()
    s_mass = Size(500.0, "g", "mass", "structured", None)
    s_vol = Size(250.0, "ml", "volume", "structured", None)
    s_pcs = Size(1.0, "pcs", "count", "structured", None)
    s_bundle = Size(1.0, "bundle", "count", "structured", None)
    s_punnet = Size(1.0, "punnet", "count", "structured", None)

    # mass vs volume -> REJECTED UNIT_FAMILY_MISMATCH
    assert gate(s_mass, s_vol, cfg) == ("REJECTED", "UNIT_FAMILY_MISMATCH")
    # volume vs count -> REJECTED UNIT_FAMILY_MISMATCH
    assert gate(s_vol, s_pcs, cfg) == ("REJECTED", "UNIT_FAMILY_MISMATCH")
    # mass vs count (in soft_kind_pairs) -> PARTIAL UNIT_KIND_SOFT
    assert gate(s_mass, s_pcs, cfg) == ("PARTIAL", "UNIT_KIND_SOFT")
    # both count with distinct base_unit -> PARTIAL UNIT_KIND_SOFT
    assert gate(s_pcs, s_bundle, cfg) == ("PARTIAL", "UNIT_KIND_SOFT")
    assert gate(s_bundle, s_punnet, cfg) == ("PARTIAL", "UNIT_KIND_SOFT")


def test_gate_one_sided_and_neither_size():
    cfg = _cfg()
    s_250 = Size(250.0, "g", "mass", "structured", None)
    s_none = Size(None, None, None, "none", None)

    # cap_ambiguous (default)
    assert gate(s_250, s_none, cfg) == ("PARTIAL", "SIZE_UNCONFIRMED")
    assert gate(s_none, s_250, cfg) == ("PARTIAL", "SIZE_UNCONFIRMED")

    # allow
    cfg_allow = replace(cfg, matching=replace(cfg.matching, size_policy="allow"))
    assert gate(s_250, s_none, cfg_allow) == ("OK", None)
    assert gate(s_none, s_250, cfg_allow) == ("OK", None)

    # neither has size
    assert gate(s_none, s_none, cfg) == ("OK", None)
