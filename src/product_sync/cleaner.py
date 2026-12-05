from __future__ import annotations

import datetime
import math
import re
import unicodedata
from typing import Any, Literal

import pandas as pd

from product_sync.config import Config
from product_sync.models import Issue, LoadedSheet

_INDIAN_GROUPING_RE = re.compile(r"^[+-]?\d{1,3}(,\d{2,3})+(\.\d+)?$")
_DECIMAL_COMMA_RE = re.compile(r"^([+-]?\d+),(\d{1,2})$")


def parse_number(raw: Any, cfg: Config) -> tuple[float | None, str | None]:
    """Parse a raw Excel cell into a float or return (None, reason_code)."""
    if raw is None or raw is pd.NA:
        return None, "BLANK"
    if isinstance(raw, (bool, datetime.date, datetime.datetime)):
        return None, "WRONG_TYPE"
    if isinstance(raw, (int, float)):
        val = float(raw)
        if math.isnan(val) or math.isinf(val):
            return None, "INVALID"
        return val, None

    text = unicodedata.normalize("NFKC", str(raw)).replace("\u00a0", " ").strip()
    lowered = text.lower()
    null_tokens = set(cfg.cleaning.null_tokens)
    if lowered in null_tokens:
        return None, "BLANK"

    for sym in cfg.cleaning.currency_symbols:
        if sym.lower() in lowered:
            text = re.sub(re.escape(sym), "", text, flags=re.IGNORECASE).strip()

    text = text.replace(" ", "")
    if not text or text.lower() in null_tokens:
        return None, "BLANK"

    if _INDIAN_GROUPING_RE.match(text):
        return float(text.replace(",", "")), None

    m_comma = _DECIMAL_COMMA_RE.match(text)
    if m_comma:
        return float(f"{m_comma.group(1)}.{m_comma.group(2)}"), "DECIMAL_COMMA_ASSUMED"

    try:
        val = float(text)
    except ValueError:
        return None, "NOT_NUMERIC"

    if math.isnan(val) or math.isinf(val):
        return None, "INVALID"
    return val, None


def _clean_text(raw: Any) -> str:
    if raw is None or raw is pd.NA:
        return ""
    if isinstance(raw, float) and math.isnan(raw):
        return ""
    s = unicodedata.normalize("NFKC", str(raw))
    return re.sub(r"\s+", " ", s).strip()


def _apply_column_policy(
    role: str,
    col: str,
    row_id: int,
    raw: Any,
    val: float | None,
    flag: str | None,
    cfg: Config,
    issues: list[Issue],
) -> float | None:
    """Apply per-column cleaning rules and record any data-quality issues."""
    if flag == "DECIMAL_COMMA_ASSUMED":
        issues.append(Issue("WARN", role, row_id, col, raw, "DECIMAL_COMMA_ASSUMED", f"parsed as {val}"))

    if role == "farmer" and col in {"sale_price", "mrp"}:
        if val is None:
            sev = "INFO" if flag == "BLANK" else "WARN"
            issues.append(Issue(sev, role, row_id, col, raw, flag or "INVALID", "set to None"))
            return None
        if val < 0:
            issues.append(Issue("WARN", role, row_id, col, raw, "NEGATIVE_PRICE", "set to None"))
            return None
        if val == 0:
            issues.append(Issue("INFO", role, row_id, col, raw, "ZERO_PRICE", "allowed"))
        return val

    if role == "farmer" and col == "delivered":
        if val is None:
            sev = "INFO" if flag == "BLANK" else "WARN"
            issues.append(Issue(sev, role, row_id, col, raw, flag or "INVALID", "set to 0.0"))
            return 0.0
        if val < 0:
            if cfg.cleaning.allow_negative_delivered:
                issues.append(Issue("WARN", role, row_id, col, raw, "NEGATIVE_DELIVERED", "allowed"))
                return val
            issues.append(Issue("WARN", role, row_id, col, raw, "NEGATIVE_DELIVERED", "set to 0.0"))
            return 0.0
        return val

    if role == "farmer" and col == "pack_size":
        if val is None:
            sev = "INFO" if flag == "BLANK" else "WARN"
            issues.append(Issue(sev, role, row_id, col, raw, "PACK_SIZE_MISSING", "set to None"))
            return None
        return val

    if role == "products" and col == "stock":
        if flag == "BLANK":
            issues.append(Issue("INFO", role, row_id, col, raw, "STOCK_BLANK_AS_ZERO", "set to 0.0"))
            return 0.0
        if val is None:
            issues.append(Issue("WARN", role, row_id, col, raw, "STOCK_INVALID", "set to None"))
            return None
        if val < 0:
            issues.append(Issue("WARN", role, row_id, col, raw, "NEGATIVE_STOCK", "allowed"))
        return val

    if role == "products" and col == "size_qty":
        if val is None:
            sev = "INFO" if flag == "BLANK" else "WARN"
            issues.append(Issue(sev, role, row_id, col, raw, "SIZE_QTY_INVALID", "set to None"))
            return None
        return val

    if val is None and flag is not None and flag != "BLANK":
        issues.append(Issue("WARN", role, row_id, col, raw, flag, "set to None"))
    return val


def clean(
    loaded: LoadedSheet,
    role: Literal["products", "farmer"],
    cfg: Config,
) -> tuple[pd.DataFrame, list[Issue]]:
    """Clean numeric and text columns of a loaded sheet."""
    df = loaded.df.copy()
    issues: list[Issue] = [
        Issue("INFO", role, None, "*", None, w, "logged") for w in loaded.warnings
    ]

    df["name_raw"] = df["name"]
    df["name"] = df["name"].map(_clean_text)
    df["name_excluded"] = df["name"].eq("")

    for idx in range(len(df)):
        if bool(df.iloc[idx]["name_excluded"]):
            row_id = int(df.iloc[idx]["row_id"])
            issues.append(Issue("WARN", role, row_id, "name", df.iloc[idx]["name_raw"], "NAME_BLANK", "row excluded"))

    numeric_cols = (
        ["sale_price", "mrp", "stock", "size_qty"]
        if role == "products"
        else ["sale_price", "mrp", "delivered", "pack_size"]
    )

    for col in numeric_cols:
        if col not in df.columns:
            continue
        cleaned_vals: list[float | None] = []
        for idx, raw in enumerate(df[col]):
            row_id = int(df.iloc[idx]["row_id"])
            val, flag = parse_number(raw, cfg)
            cleaned_vals.append(_apply_column_policy(role, col, row_id, raw, val, flag, cfg, issues))
        df[col] = pd.Series(cleaned_vals, index=df.index, dtype=object)

    if "sale_price" in df.columns and "mrp" in df.columns:
        for idx in range(len(df)):
            sp = df.iloc[idx]["sale_price"]
            mrp = df.iloc[idx]["mrp"]
            if sp is not None and mrp is not None and float(sp) > float(mrp):
                row_id = int(df.iloc[idx]["row_id"])
                if role == "products":
                    issues.append(Issue("INFO", role, row_id, "sale_price", sp, "CATALOGUE_SALE_GT_MRP", f"{sp} > {mrp}"))
                elif cfg.cleaning.block_on_price_inconsistency:
                    df.iloc[idx, df.columns.get_loc("sale_price")] = None
                    df.iloc[idx, df.columns.get_loc("mrp")] = None
                    issues.append(Issue("WARN", role, row_id, "sale_price", sp, "SALE_GT_MRP", "blocked price update"))
                else:
                    issues.append(Issue("WARN", role, row_id, "sale_price", sp, "SALE_GT_MRP", f"{sp} > {mrp}"))

    return df, issues
