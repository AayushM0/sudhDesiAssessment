from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
import yaml

from product_sync.models import ConfigError


@dataclass(frozen=True)
class FilesConfig:
    products_sheet: str | None
    farmer_sheet: str | None
    header_search_rows: int


@dataclass(frozen=True)
class ColumnsConfig:
    products: dict[str, tuple[str, ...]]
    farmer: dict[str, tuple[str, ...]]
    required_products: tuple[str, ...]
    required_farmer: tuple[str, ...]
    header_fuzzy_min_score: int


@dataclass(frozen=True)
class StockConfig:
    stock_mode: str


@dataclass(frozen=True)
class TfidfConfig:
    analyzer: str
    ngram: tuple[int, int]


@dataclass(frozen=True)
class MatchingConfig:
    top_k: int
    auto_threshold: float
    review_threshold: float
    margin: float
    blend_fuzz: float
    blend_tfidf: float
    size_policy: str
    alias_score_cap: float
    tfidf: TfidfConfig
    max_variants: int


@dataclass(frozen=True)
class NormalizeConfig:
    stopwords: tuple[str, ...]
    noise_words: tuple[str, ...]
    drop_non_latin: bool
    split_on_slash: bool


@dataclass(frozen=True)
class CategoryConfig:
    category_map: dict[str, tuple[str, ...]]
    review_only_categories: tuple[str, ...]


@dataclass(frozen=True)
class CleaningConfig:
    null_tokens: tuple[str, ...]
    currency_symbols: tuple[str, ...]
    allow_negative_delivered: bool
    price_decimals: int
    qty_decimals: int
    block_on_price_inconsistency: bool
    price_jump_ratio: float


@dataclass(frozen=True)
class SafetyConfig:
    require_unique_farmer_rows: bool
    idempotency_ledger: str


@dataclass(frozen=True)
class PathsConfig:
    aliases: str
    work_dir: str
    output_dir: str


@dataclass(frozen=True)
class Config:
    files: FilesConfig
    columns: ColumnsConfig
    stock: StockConfig
    matching: MatchingConfig
    normalize: NormalizeConfig
    units: dict[str, tuple[str, float]]
    base_kinds: dict[str, str]
    soft_kind_pairs: tuple[tuple[str, str], ...]
    category: CategoryConfig
    cleaning: CleaningConfig
    safety: SafetyConfig
    paths: PathsConfig


def _require_section(raw: dict[str, Any], key: str) -> dict[str, Any]:
    val = raw.get(key)
    if not isinstance(val, dict):
        raise ConfigError(f"Missing or invalid config section: '{key}'")
    return val


def load_config(path: Path) -> Config:
    """Load and validate configuration from a YAML file."""
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"Config file not found: {path}")

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(f"Config root must be a mapping in {path}")

    # files
    files_raw = _require_section(raw, "files")
    header_search_rows = int(files_raw.get("header_search_rows", 15))
    if header_search_rows < 1:
        raise ConfigError("files.header_search_rows must be >= 1")
    files_cfg = FilesConfig(
        products_sheet=files_raw.get("products_sheet"),
        farmer_sheet=files_raw.get("farmer_sheet"),
        header_search_rows=header_search_rows,
    )

    # columns
    cols_raw = _require_section(raw, "columns")
    prod_cols_raw = _require_section(cols_raw, "products")
    farm_cols_raw = _require_section(cols_raw, "farmer")
    req_raw = _require_section(cols_raw, "required")

    prod_cols = {k: tuple(str(x) for x in (v or [])) for k, v in prod_cols_raw.items()}
    farm_cols = {k: tuple(str(x) for x in (v or [])) for k, v in farm_cols_raw.items()}
    req_prod = tuple(str(x) for x in (req_raw.get("products") or []))
    req_farm = tuple(str(x) for x in (req_raw.get("farmer") or []))

    for col in req_prod:
        if col not in prod_cols or not prod_cols[col]:
            raise ConfigError(f"columns.required.products references undeclared column '{col}'")
    for col in req_farm:
        if col not in farm_cols or not farm_cols[col]:
            raise ConfigError(f"columns.required.farmer references undeclared column '{col}'")

    header_fuzzy_min = int(raw.get("header_fuzzy_min_score", 90))
    if not (0 <= header_fuzzy_min <= 100):
        raise ConfigError("header_fuzzy_min_score must be between 0 and 100")

    columns_cfg = ColumnsConfig(
        products=prod_cols,
        farmer=farm_cols,
        required_products=req_prod,
        required_farmer=req_farm,
        header_fuzzy_min_score=header_fuzzy_min,
    )

    # stock
    stock_raw = _require_section(raw, "stock")
    stock_mode = str(stock_raw.get("stock_mode", ""))
    if stock_mode not in {"packs", "delivered"}:
        raise ConfigError(f"stock.stock_mode must be 'packs' or 'delivered', got '{stock_mode}'")
    stock_cfg = StockConfig(stock_mode=stock_mode)

    # matching
    match_raw = _require_section(raw, "matching")
    auto_t = float(match_raw.get("auto_threshold", 88))
    review_t = float(match_raw.get("review_threshold", 70))
    margin = float(match_raw.get("margin", 6))
    if not (0 <= review_t <= auto_t <= 100):
        raise ConfigError(
            f"matching thresholds must satisfy 0 <= review_threshold ({review_t}) <= auto_threshold ({auto_t}) <= 100"
        )
    if margin < 0:
        raise ConfigError(f"matching.margin must be >= 0, got {margin}")

    blend_raw = _require_section(match_raw, "blend")
    fuzz_w = float(blend_raw.get("fuzz", 0.0))
    tfidf_w = float(blend_raw.get("tfidf", 0.0))
    if abs((fuzz_w + tfidf_w) - 1.0) > 1e-6:
        raise ConfigError(
            f"matching.blend weights must sum to 1.0, got {fuzz_w} + {tfidf_w} = {fuzz_w + tfidf_w}"
        )

    tfidf_raw = _require_section(match_raw, "tfidf")
    ngram_raw = tfidf_raw.get("ngram", [2, 3])
    if not isinstance(ngram_raw, (list, tuple)) or len(ngram_raw) != 2:
        raise ConfigError("matching.tfidf.ngram must be a 2-element list")

    matching_cfg = MatchingConfig(
        top_k=int(match_raw.get("top_k", 5)),
        auto_threshold=auto_t,
        review_threshold=review_t,
        margin=margin,
        blend_fuzz=fuzz_w,
        blend_tfidf=tfidf_w,
        size_policy=str(match_raw.get("size_policy", "cap_ambiguous")),
        alias_score_cap=float(match_raw.get("alias_score_cap", 95)),
        tfidf=TfidfConfig(
            analyzer=str(tfidf_raw.get("analyzer", "char_wb")),
            ngram=(int(ngram_raw[0]), int(ngram_raw[1])),
        ),
        max_variants=int(match_raw.get("max_variants", 4)),
    )

    # normalize
    norm_raw = _require_section(raw, "normalize")
    norm_cfg = NormalizeConfig(
        stopwords=tuple(str(x) for x in (norm_raw.get("stopwords") or [])),
        noise_words=tuple(str(x) for x in (norm_raw.get("noise_words") or [])),
        drop_non_latin=bool(norm_raw.get("drop_non_latin", True)),
        split_on_slash=bool(norm_raw.get("split_on_slash", True)),
    )

    # units & base_kinds
    base_kinds_raw = _require_section(raw, "base_kinds")
    base_kinds = {str(k): str(v) for k, v in base_kinds_raw.items()}

    units_raw = _require_section(raw, "units")
    units: dict[str, tuple[str, float]] = {}
    for unit_key, spec in units_raw.items():
        if not isinstance(spec, (list, tuple)) or len(spec) != 2:
            raise ConfigError(f"units.{unit_key} must be [base_unit, multiplier]")
        base_unit = str(spec[0])
        mult = float(spec[1])
        if base_unit not in base_kinds:
            raise ConfigError(
                f"units.{unit_key} references unknown base_unit '{base_unit}' not in base_kinds"
            )
        if mult <= 0:
            raise ConfigError(f"units.{unit_key} multiplier must be > 0, got {mult}")
        units[str(unit_key)] = (base_unit, mult)

    soft_pairs_raw = raw.get("soft_kind_pairs") or []
    if not isinstance(soft_pairs_raw, (list, tuple)):
        raise ConfigError("soft_kind_pairs must be a list of 2-element pairs")
    known_kinds = set(base_kinds.values())
    parsed_soft_pairs: list[tuple[str, str]] = []
    for pair in soft_pairs_raw:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ConfigError(f"soft_kind_pairs entry must be a 2-element sequence, got {pair!r}")
        k1, k2 = str(pair[0]), str(pair[1])
        if k1 not in known_kinds or k2 not in known_kinds:
            raise ConfigError(
                f"soft_kind_pairs entry {pair!r} references unknown kind (known: {sorted(known_kinds)})"
            )
        parsed_soft_pairs.append((k1, k2))
    soft_kind_pairs = tuple(parsed_soft_pairs)

    # category
    cat_raw = _require_section(raw, "category")
    cat_map_raw = cat_raw.get("category_map") or {}
    category_cfg = CategoryConfig(
        category_map={str(k): tuple(str(x) for x in v) for k, v in cat_map_raw.items()},
        review_only_categories=tuple(str(x) for x in (cat_raw.get("review_only_categories") or [])),
    )

    # cleaning
    clean_raw = _require_section(raw, "cleaning")
    cleaning_cfg = CleaningConfig(
        null_tokens=tuple(str(x) for x in (clean_raw.get("null_tokens") or [])),
        currency_symbols=tuple(str(x) for x in (clean_raw.get("currency_symbols") or [])),
        allow_negative_delivered=bool(clean_raw.get("allow_negative_delivered", False)),
        price_decimals=int(clean_raw.get("price_decimals", 2)),
        qty_decimals=int(clean_raw.get("qty_decimals", 3)),
        block_on_price_inconsistency=bool(clean_raw.get("block_on_price_inconsistency", False)),
        price_jump_ratio=float(clean_raw.get("price_jump_ratio", 3.0)),
    )

    # safety
    safety_raw = _require_section(raw, "safety")
    safety_cfg = SafetyConfig(
        require_unique_farmer_rows=bool(safety_raw.get("require_unique_farmer_rows", True)),
        idempotency_ledger=str(safety_raw.get("idempotency_ledger", "output/run_log.json")),
    )

    # paths
    paths_raw = _require_section(raw, "paths")
    paths_cfg = PathsConfig(
        aliases=str(paths_raw.get("aliases", "aliases.csv")),
        work_dir=str(paths_raw.get("work_dir", "work")),
        output_dir=str(paths_raw.get("output_dir", "output")),
    )

    return Config(
        files=files_cfg,
        columns=columns_cfg,
        stock=stock_cfg,
        matching=matching_cfg,
        normalize=norm_cfg,
        units=units,
        base_kinds=base_kinds,
        soft_kind_pairs=soft_kind_pairs,
        category=category_cfg,
        cleaning=cleaning_cfg,
        safety=safety_cfg,
        paths=paths_cfg,
    )
