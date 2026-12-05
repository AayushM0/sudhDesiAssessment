from __future__ import annotations

import datetime
import math
import re
import unicodedata
from typing import Any, Literal

import pandas as pd

from product_sync.config import Config
from product_sync.models import Issue, LoadedSheet

_INDIAN_GROUPING_RE = re.compile(r"^\d{1,3}(,\d{2,3})+(\.\d+)?$")
_DECIMAL_COMMA_RE = re.compile(r"^(\d+),(\d{1,2})$")


def parse_number(raw: Any, cfg: Config) -> tuple[float | None, str | None]:
    """Parse a raw Excel cell into a float or return (None, reason_code)."""
    if raw is None:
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
    if lowered in set(cfg.cleaning.null_tokens):
        return None, "BLANK"

    for sym in cfg.cleaning.currency_symbols:
        sym_l = sym.lower()
        if sym_l in lowered:
            text = re.sub(re.escape(sym), "", text, flags=re.IGNORECASE).strip()

    text = text.replace(" ", "")
    if not text or text.lower() in set(cfg.cleaning.null_tokens):
        return None, "BLANK"

    if _INDIAN_GROUPING_RE.match(text):
        text = text.replace(",", "")
        return float(text), None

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
    if raw is None:
        return ""
    s = unicodedata.normalize("NFKC", str(raw))
    return re.sub(r"\s+", " ", s).strip()


def clean(
    loaded: LoadedSheet,
    role: Literal["products", "farmer"],
    cfg: Config,
) -> tuple[pd.DataFrame, list[Issue]]:
    """Clean numeric and text columns of a loaded sheet."""
    df = loaded.df.copy()
    issues: list[Issue] = []

    for w in loaded.warnings:
        issues.append(
            Issue(
                severity="INFO",
                file=role,
                row_id=None,
                column="*",
                raw_value=None,
                issue=w,
                action="logged",
            )
        )

    df["name_raw"] = df["name"]
    df["name"] = df["name"].map(_clean_text)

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
            if flag == "DECIMAL_COMMA_ASSUMED":
                issues.append(
                    Issue(
                        severity="WARN",
                        file=role,
                        row_id=row_id,
                        column=col,
                        raw_value=raw,
                        issue="DECIMAL_COMMA_ASSUMED",
                        action=f"parsed as {val}",
                    )
                )
            elif flag is not None and flag != "BLANK":
                issues.append(
                    Issue(
                        severity="WARN",
                        file=role,
                        row_id=row_id,
                        column=col,
                        raw_value=raw,
                        issue=flag,
                        action="set to None",
                    )
                )
            cleaned_vals.append(val)
        df[col] = pd.Series(cleaned_vals, index=df.index, dtype=object)

    return df, issues
