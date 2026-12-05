from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
import pandas as pd

EXIT_OK = 0
EXIT_ERR = 1
EXIT_CONFIG = 2
EXIT_INPUT = 3
EXIT_ALREADY_APPLIED = 4
EXIT_VERIFICATION = 5


class ConfigError(Exception):
    """Raised when configuration loading or validation fails."""


class InputError(Exception):
    """Raised when an input workbook, sheet, or required column is invalid."""


class AlreadyAppliedError(Exception):
    """Raised when the farmer file SHA-256 is already present in the run ledger."""


class VerificationError(Exception):
    """Raised when post-update cell-by-cell preservation verification fails."""


@dataclass(frozen=True)
class PreparedFile:
    working_path: Path
    original_path: Path
    fmt: str
    warnings: list[str] = field(default_factory=list)


@dataclass
class LoadedSheet:
    df: pd.DataFrame
    header_row: int
    col_index: dict[str, int]
    sheet_name: str
    path_sha256: str
    working_path: Path
    fmt: str
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Issue:
    severity: str
    file: str
    row_id: int | None
    column: str
    raw_value: Any
    issue: str
    action: str


@dataclass(frozen=True)
class Size:
    base_qty: float | None
    base_unit: str | None
    kind: str | None
    source: Literal["structured", "name", "none"]
    flag: str | None = None


@dataclass(frozen=True)
class NameParts:
    core: str
    variants: list[str]
    fingerprints: list[str]
    qualifiers: str
    flags: list[str] = field(default_factory=list)


@dataclass
class UpdateResult:
    out_path: Path | None
    updated_count: int
    verified_cells: int
    dropped_parts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    change_log: list[dict[str, Any]] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    already_applied_would_block: bool = False


def clean_str(val: Any) -> str:
    """Return a stripped string for cell values, treating None/NA/NaN as empty."""
    if val is None or val is pd.NA:
        return ""
    if isinstance(val, float) and math.isnan(val):
        return ""
    return str(val).strip()


def is_blank_name_row(row: pd.Series) -> bool:
    """Return True if a row has an empty/excluded name after normalization."""
    flags = row.get("name_flags")
    if isinstance(flags, (list, tuple, set)) and "NAME_EMPTY" in flags:
        return True
    core = clean_str(row.get("core"))
    raw_variants = row.get("variants")
    variants = [v for v in (raw_variants if isinstance(raw_variants, (list, tuple)) else []) if clean_str(v)]
    return not core or not variants
