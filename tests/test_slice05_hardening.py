from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import openpyxl
import pandas as pd
import pytest
import yaml

from product_sync.config import Config, load_config
from product_sync.models import Issue
from product_sync.reporter import EMPTY_CHANGELOG_COLUMNS, write_report
from product_sync.resolver import resolve
from tests.fixtures.make_fixtures import make_farmer_workbook, make_products_workbook


REPO_ROOT = Path(__file__).resolve().parents[1]
REPO_CONFIG = REPO_ROOT / "config.yaml"


def _write_cfg(tmp_path: Path, mutator) -> Path:
    data = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    mutator(data)
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


def test_config_malformed_soft_kind_pairs_raises_config_error(tmp_path: Path):
    from product_sync.models import ConfigError

    p1 = _write_cfg(tmp_path, lambda d: d.update({"soft_kind_pairs": [["count"]]}))
    with pytest.raises(ConfigError, match="soft_kind_pairs"):
        load_config(p1)

    p2 = _write_cfg(tmp_path, lambda d: d.update({"soft_kind_pairs": [["count", "unknown_kind"]]}))
    with pytest.raises(ConfigError, match="soft_kind_pairs"):
        load_config(p2)


def test_reporter_empty_changelog_writes_explicit_headers_and_handles_pd_na(tmp_path: Path):
    report_path = tmp_path / "report.xlsx"
    write_report(
        report_path,
        decisions=[],
        change_log=[],
        issues=[
            Issue("INFO", "farmer", 2, "sale_price", None, "PRICE_BLANK", "kept old"),
            Issue("WARN", "farmer", 3, "mrp", pd.NA, "PRICE_BLANK", "kept old"),
        ],
        farmer=pd.DataFrame(),
        products=pd.DataFrame(),
        summary={"timestamp": "2026-01-01T00:00:00Z", "dry_run": True},
    )
    cl = pd.read_csv(tmp_path / "change_log.csv")
    assert list(cl.columns) == EMPTY_CHANGELOG_COLUMNS
    assert len(cl) == 0

    wb = openpyxl.load_workbook(report_path)
    assert wb.sheetnames == ["Summary", "Updated", "Ambiguous", "Unmatched", "Data Issues"]
    ws_iss = wb["Data Issues"]
    assert ws_iss.cell(row=3, column=5).value is None
    wb.close()


def test_resolver_matched_has_priority_over_ambiguous_in_conflict_pass():
    cfg = load_config(REPO_CONFIG)
    farmer = pd.DataFrame([
        {
            "row_id": 2,
            "core": "palak",
            "variants": ["palak"],
            "fingerprints": ["palak"],
            "name_flags": [],
            "packs": 1.0,
            "packs_integral": True,
            "size_base_qty": 250.0,
            "size_base_unit": "g",
        },
        {
            "row_id": 3,
            "core": "spinach",
            "variants": ["spinach"],
            "fingerprints": ["spinach"],
            "name_flags": [],
            "packs": 1.0,
            "packs_integral": True,
            "size_base_qty": 250.0,
            "size_base_unit": "g",
        },
    ])
    products = pd.DataFrame([
        {
            "row_id": 10,
            "core": "palak",
            "variants": ["palak"],
            "fingerprints": ["palak"],
            "item_code": "P10",
            "variant_label": "250 g",
            "size_base_qty": 250.0,
            "size_base_unit": "g",
        }
    ])
    # Farmer row 2 is AMBIGUOUS (score 95.0, higher than row 3, but cat_flag); Farmer row 3 is MATCHED (score 88.0, FUZZY)
    # Both compete for product_row_id=10. MATCHED row 3 must win even against a higher-scoring AMBIGUOUS row!
    candidates = pd.DataFrame([
        {"farmer_row_id": 2, "product_row_id": 10, "score": 95.0, "tier": "FUZZY", "gate": "OK", "gate_reason": "", "cat_flag": "CATEGORY_REVIEW_ONLY"},
        {"farmer_row_id": 3, "product_row_id": 10, "score": 88.0, "tier": "FUZZY", "gate": "OK", "gate_reason": "", "cat_flag": None},
    ])
    out = resolve(candidates, farmer, products, cfg)
    r3 = out[out["farmer_row_id"] == 3].iloc[0]
    assert r3["status"] == "MATCHED"
    assert int(r3["product_row_id"]) == 10


def test_resolver_duplicate_farmer_row_with_no_candidates_is_ambiguous():
    cfg = load_config(REPO_CONFIG)
    farmer = pd.DataFrame([
        {
            "row_id": 2,
            "core": "mystery",
            "variants": ["mystery"],
            "fingerprints": ["mystery"],
            "name_flags": [],
            "packs": 1.0,
            "packs_integral": True,
            "size_base_qty": 500.0,
            "size_base_unit": "g",
        },
        {
            "row_id": 3,
            "core": "mystery",
            "variants": ["mystery"],
            "fingerprints": ["mystery"],
            "name_flags": [],
            "packs": 1.0,
            "packs_integral": True,
            "size_base_qty": 500.0,
            "size_base_unit": "g",
        },
    ])
    products = pd.DataFrame([
        {
            "row_id": 10,
            "core": "other",
            "variants": ["other"],
            "fingerprints": ["other"],
            "item_code": "P10",
            "variant_label": "500 g",
            "size_base_qty": 500.0,
            "size_base_unit": "g",
        }
    ])
    out = resolve(pd.DataFrame(), farmer, products, cfg)
    assert all(out["status"] == "AMBIGUOUS")
    assert all("DUPLICATE_FARMER_ROW" in rc for rc in out["reason_codes"])


def test_cli_stage_writes_work_csv_and_run_log(tmp_path: Path):
    products = make_products_workbook(tmp_path / "products.xlsx")
    farmer = make_farmer_workbook(tmp_path / "farmer.xlsx")
    work_dir = tmp_path / "work"
    out_dir = tmp_path / "out"

    cfg_data = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    cfg_data["paths"]["work_dir"] = str(work_dir)
    cfg_data["paths"]["output_dir"] = str(out_dir)
    cfg_data["safety"]["idempotency_ledger"] = str(out_dir / "run_log.json")
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg_data), encoding="utf-8")

    env = os.environ.copy()
    src_dir = str(REPO_ROOT / "src")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_dir

    for stage in ("load", "clean", "attributes", "match", "resolve", "update", "report"):
        res = subprocess.run(
            [
                sys.executable, "-m", "product_sync", "run",
                "--products", str(products),
                "--farmer", str(farmer),
                "--config", str(cfg_path),
                "--out", str(out_dir),
                "--stage", stage,
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, f"stage={stage} failed:\n{res.stdout}\n{res.stderr}"
        assert (work_dir / f"{stage}.csv").exists(), f"missing work/{stage}.csv"

    assert (out_dir / "run.log").exists()
    assert (out_dir / "report.xlsx").exists()


def test_cli_stage_resolve_consumes_match_pkl_and_invalidates_downstream(tmp_path: Path, monkeypatch):
    from product_sync import cli

    products = make_products_workbook(tmp_path / "products.xlsx")
    farmer = make_farmer_workbook(tmp_path / "farmer.xlsx")
    work_dir = tmp_path / "work"
    out_dir = tmp_path / "out"

    cfg_data = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    cfg_data["paths"]["work_dir"] = str(work_dir)
    cfg_data["paths"]["output_dir"] = str(out_dir)
    cfg_data["safety"]["idempotency_ledger"] = str(out_dir / "run_log.json")
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg_data), encoding="utf-8")

    # Run match stage first to produce match.pkl
    rc = cli.main([
        "run", "--products", str(products), "--farmer", str(farmer),
        "--config", str(cfg_path), "--out", str(out_dir), "--stage", "match",
    ])
    assert rc == 0
    assert (work_dir / "match.pkl").is_file()

    # Running resolve stage must consume match.pkl and NOT call build_candidates
    def _boom(*args, **kwargs):
        raise AssertionError("build_candidates should not be called when match.pkl exists")

    monkeypatch.setattr(cli, "build_candidates", _boom)
    rc2 = cli.main([
        "run", "--products", str(products), "--farmer", str(farmer),
        "--config", str(cfg_path), "--out", str(out_dir), "--stage", "resolve",
    ])
    assert rc2 == 0
    assert (work_dir / "resolve.pkl").is_file()

    # Re-running attributes stage must invalidate downstream match.pkl and resolve.pkl
    rc3 = cli.main([
        "run", "--products", str(products), "--farmer", str(farmer),
        "--config", str(cfg_path), "--out", str(out_dir), "--stage", "attributes",
    ])
    assert rc3 == 0
    assert not (work_dir / "match.pkl").exists()
    assert not (work_dir / "resolve.pkl").exists()
