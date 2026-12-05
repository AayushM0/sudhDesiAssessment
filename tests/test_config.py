from __future__ import annotations

from pathlib import Path
import pytest
import yaml

from product_sync.config import load_config
from product_sync.models import ConfigError


REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def _write_cfg(tmp_path: Path, mutator) -> Path:
    data = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    mutator(data)
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


def test_load_valid_config():
    cfg = load_config(REPO_CONFIG)
    assert cfg.files.products_sheet == "Products"
    assert cfg.files.farmer_sheet == "Product Orders"
    assert cfg.stock.stock_mode == "packs"
    assert cfg.matching.auto_threshold == 88
    assert cfg.matching.review_threshold == 75
    assert cfg.units["kg"] == ("g", 1000.0)
    assert cfg.base_kinds["bundle"] == "count"


def test_config_is_frozen():
    cfg = load_config(REPO_CONFIG)
    with pytest.raises((AttributeError, TypeError)):
        cfg.stock.stock_mode = "delivered"  # type: ignore[misc]


def test_missing_config_raises_config_error(tmp_path: Path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "does_not_exist.yaml")


def test_bad_thresholds_raise_config_error(tmp_path: Path):
    p = _write_cfg(
        tmp_path,
        lambda d: d["matching"].update({"review_threshold": 95, "auto_threshold": 80}),
    )
    with pytest.raises(ConfigError, match="matching"):
        load_config(p)


def test_negative_margin_raises_config_error(tmp_path: Path):
    p = _write_cfg(tmp_path, lambda d: d["matching"].update({"margin": -1}))
    with pytest.raises(ConfigError, match="margin"):
        load_config(p)


def test_bad_stock_mode_raises_config_error(tmp_path: Path):
    p = _write_cfg(tmp_path, lambda d: d["stock"].update({"stock_mode": "boxes"}))
    with pytest.raises(ConfigError, match="stock_mode"):
        load_config(p)


def test_bad_blend_sum_raises_config_error(tmp_path: Path):
    p = _write_cfg(
        tmp_path,
        lambda d: d["matching"].update({"blend": {"fuzz": 0.5, "tfidf": 0.4}}),
    )
    with pytest.raises(ConfigError, match="blend"):
        load_config(p)


def test_unit_unknown_base_unit_raises_config_error(tmp_path: Path):
    p = _write_cfg(
        tmp_path,
        lambda d: d["units"].update({"box": ["unknown_base", 1]}),
    )
    with pytest.raises(ConfigError, match="units"):
        load_config(p)


def test_unit_non_positive_multiplier_raises_config_error(tmp_path: Path):
    p = _write_cfg(
        tmp_path,
        lambda d: d["units"].update({"g": ["g", 0]}),
    )
    with pytest.raises(ConfigError, match="units"):
        load_config(p)


def test_missing_required_column_declaration_raises_config_error(tmp_path: Path):
    p = _write_cfg(tmp_path, lambda d: d["columns"]["products"].pop("stock"))
    with pytest.raises(ConfigError, match="columns"):
        load_config(p)
