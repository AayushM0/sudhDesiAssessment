from __future__ import annotations

import math
import re
import unicodedata
from typing import Any, Literal

import pandas as pd

from product_sync.config import Config
from product_sync.models import NameParts, Size

_BRACKET_RE = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_PACK_OF_RE = re.compile(r"\b(?:pack|pkt|set|box)\s+of\s+(\d+)\b", re.IGNORECASE)
_ASCII_ALNUM_RE = re.compile(r"[a-z0-9]")
_SPACED_DASH_RE = re.compile(r"\s+[-\u2013\u2014]\s*|\s*[-\u2013\u2014]\s+")


def _is_blank(val: Any, null_tokens: tuple[str, ...]) -> bool:
    if val is None:
        return True
    if isinstance(val, float) and math.isnan(val):
        return True
    s = unicodedata.normalize("NFKC", str(val)).strip().lower()
    return s in set(null_tokens) or s == ""


def _parse_positive_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if (not math.isnan(f) and not math.isinf(f) and f > 0) else None
    s = unicodedata.normalize("NFKC", str(val)).strip()
    if not s:
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return f if (not math.isnan(f) and not math.isinf(f) and f > 0) else None


def _unit_alt_pattern(cfg: Config) -> str:
    keys = sorted(cfg.units.keys(), key=len, reverse=True)
    return "|".join(re.escape(k) for k in keys)


def parse_unit_cell(raw: Any, cfg: Config) -> tuple[str | None, float | None, str | None]:
    """Parse a unit cell into (unit_key, embedded_number, flag)."""
    if _is_blank(raw, cfg.cleaning.null_tokens):
        return None, None, None

    norm = unicodedata.normalize("NFKC", str(raw)).strip().lower().rstrip(".")
    if not norm or norm in set(cfg.cleaning.null_tokens):
        return None, None, None

    units_lower = {k.lower(): k for k in cfg.units}
    if norm in units_lower:
        return units_lower[norm], None, None

    unit_alt = _unit_alt_pattern(cfg)
    if unit_alt:
        m = re.match(rf"^(\d+(?:\.\d+)?)\s*({unit_alt})$", norm, flags=re.IGNORECASE)
        if m:
            num = float(m.group(1))
            if num <= 0:
                return None, None, "UNKNOWN_UNIT"
            ukey = units_lower[m.group(2).lower()]
            return ukey, num, "UNIT_CELL_HAS_NUMBER"

    return None, None, "UNKNOWN_UNIT"


def _overlaps(span: tuple[int, int], existing: list[tuple[int, int]]) -> bool:
    s0, s1 = span
    return any(not (s1 <= e0 or s0 >= e1) for e0, e1 in existing)


def _eval_num_token(tok: str) -> float | None:
    if "/" in tok:
        num_s, den_s = tok.split("/", 1)
        den = float(den_s)
        if den == 0:
            return None
        return float(num_s) / den
    return float(tok)


def extract_quantity(text: str, cfg: Config) -> tuple[Size | None, list[tuple[int, int]]]:
    """Extract name-embedded quantity Size and character spans from text."""
    if not text:
        return None, []

    norm = unicodedata.normalize("NFKC", str(text)).casefold()
    unit_alt = _unit_alt_pattern(cfg)
    units_lower = {k.lower(): k for k in cfg.units}

    matches: list[tuple[float, str, tuple[int, int]]] = []
    spans: list[tuple[int, int]] = []

    if unit_alt:
        multi_re = re.compile(
            rf"(\d+)\s*[x×*]\s*(\d+(?:\.\d+)?)\s*({unit_alt})\b",
            flags=re.IGNORECASE,
        )
        for m in multi_re.finditer(norm):
            n = float(m.group(1))
            q = float(m.group(2))
            ukey = units_lower[m.group(3).lower()]
            base_unit, mult = cfg.units[ukey]
            matches.append((n * q * mult, base_unit, m.span()))
            spans.append(m.span())

        single_re = re.compile(
            rf"(?<![\w.])(\d+(?:\.\d+)?|\d+/\d+)\s*({unit_alt})\b",
            flags=re.IGNORECASE,
        )
        for m in single_re.finditer(norm):
            if _overlaps(m.span(), spans):
                continue
            val = _eval_num_token(m.group(1))
            if val is None or val <= 0:
                continue
            ukey = units_lower[m.group(2).lower()]
            base_unit, mult = cfg.units[ukey]
            matches.append((val * mult, base_unit, m.span()))
            spans.append(m.span())

    for m in _PACK_OF_RE.finditer(norm):
        if _overlaps(m.span(), spans):
            continue
        n = float(m.group(1))
        if n > 0:
            matches.append((n, "pcs", m.span()))
            spans.append(m.span())

    if not matches:
        return None, []

    distinct: list[tuple[float, str]] = []
    for qty, b_unit, _ in matches:
        if not any(b_unit == du and math.isclose(qty, dq, rel_tol=1e-9) for dq, du in distinct):
            distinct.append((qty, b_unit))

    if len(distinct) >= 2:
        return Size(base_qty=None, base_unit=None, kind=None, source="name", flag="MULTI_QTY"), spans

    qty, b_unit = distinct[0]
    kind = cfg.base_kinds.get(b_unit)
    return Size(base_qty=qty, base_unit=b_unit, kind=kind, source="name", flag=None), spans


def resolve_size(name_text: str, qty_cell: Any, unit_cell: Any, cfg: Config) -> Size:
    """Resolve canonical Size from structured cells and unbracketed product name."""
    qty = _parse_positive_float(qty_cell)
    unit_key, embedded_num, unit_flag = parse_unit_cell(unit_cell, cfg)

    struct_size: Size | None = None
    if unit_key is not None:
        base_unit, mult = cfg.units[unit_key]
        kind = cfg.base_kinds.get(base_unit)
        if embedded_num is not None:
            if qty is not None:
                if math.isclose(qty, embedded_num, rel_tol=1e-9):
                    struct_size = Size(
                        base_qty=embedded_num * mult,
                        base_unit=base_unit,
                        kind=kind,
                        source="structured",
                        flag="UNIT_CELL_HAS_NUMBER",
                    )
                else:
                    return Size(
                        base_qty=None,
                        base_unit=None,
                        kind=None,
                        source="structured",
                        flag="SIZE_CONFLICT",
                    )
            else:
                struct_size = Size(
                    base_qty=embedded_num * mult,
                    base_unit=base_unit,
                    kind=kind,
                    source="structured",
                    flag="UNIT_CELL_HAS_NUMBER",
                )
        elif qty is not None:
            struct_size = Size(
                base_qty=qty * mult,
                base_unit=base_unit,
                kind=kind,
                source="structured",
                flag=None,
            )

    unbracketed = _BRACKET_RE.sub(" ", name_text or "")
    name_size, _ = extract_quantity(unbracketed, cfg)

    if struct_size is not None and name_size is not None and name_size.base_qty is not None:
        if (
            struct_size.base_unit == name_size.base_unit
            and math.isclose(struct_size.base_qty, name_size.base_qty, rel_tol=1e-9)
        ):
            return struct_size
        return Size(
            base_qty=None,
            base_unit=None,
            kind=None,
            source="structured",
            flag="SIZE_CONFLICT",
        )

    if struct_size is not None:
        return struct_size
    if name_size is not None:
        return name_size
    return Size(
        base_qty=None,
        base_unit=None,
        kind=None,
        source="none",
        flag="UNKNOWN_UNIT" if unit_flag == "UNKNOWN_UNIT" else None,
    )


def _strip_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    out = text
    for start, end in sorted(spans, reverse=True):
        out = f"{out[:start]} {out[end:]}"
    return out


def build_name_parts(raw_name: str, cfg: Config) -> NameParts:
    """Normalize a product name into core, slash-variants, fingerprints, qualifiers, and flags."""
    t = unicodedata.normalize("NFKC", str(raw_name or "")).casefold()

    qualifiers: list[str] = []
    for m in _BRACKET_RE.finditer(t):
        inner = m.group(0)[1:-1]
        if _ASCII_ALNUM_RE.search(inner):
            cleaned_inner = re.sub(r"\s+", " ", inner).strip()
            if cleaned_inner:
                qualifiers.append(cleaned_inner)
    t = _BRACKET_RE.sub(" ", t)

    _, spans = extract_quantity(t, cfg)
    t = _strip_spans(t, spans).replace(",", " ")

    noise_words = {w.casefold() for w in cfg.normalize.noise_words}
    stopwords = {w.casefold() for w in cfg.normalize.stopwords}

    segments = _SPACED_DASH_RE.split(t)
    kept_segments: list[str] = []
    for seg in segments:
        words = re.findall(r"[^\W_]+", seg)
        if words and not all(w in noise_words for w in words):
            kept_segments.append(seg)
    t = " ".join(kept_segments)

    if cfg.normalize.split_on_slash:
        raw_parts = t.split("/")[: cfg.matching.max_variants]
    else:
        raw_parts = [t]

    tokenized_parts: list[list[str]] = []
    for part in raw_parts:
        cleaned = re.sub(r"[^\w.]", " ", part)
        cleaned = re.sub(r"(?<!\d)\.(?!\d)", " ", cleaned)
        tokenized_parts.append([tok for tok in cleaned.split() if tok])

    flags: list[str] = []
    if cfg.normalize.drop_non_latin:
        has_any_tokens = any(tokenized_parts)
        latin_parts = [
            [tok for tok in toks if _ASCII_ALNUM_RE.search(tok)]
            for toks in tokenized_parts
        ]
        if any(latin_parts):
            tokenized_parts = latin_parts
        elif has_any_tokens:
            flags.append("NON_LATIN_ONLY")

    drop_words = stopwords | noise_words
    variants: list[str] = []
    seen_variants: set[str] = set()
    for toks in tokenized_parts:
        kept = [tok for tok in toks if tok not in drop_words]
        variant = " ".join(kept)
        if variant and variant not in seen_variants:
            seen_variants.add(variant)
            variants.append(variant)

    core = variants[0] if variants else ""
    fingerprints = [" ".join(sorted(set(v.split()))) for v in variants]
    if not variants:
        flags.append("NAME_EMPTY")

    return NameParts(
        core=core,
        variants=variants,
        fingerprints=fingerprints,
        qualifiers="; ".join(qualifiers),
        flags=flags,
    )


def add_attributes(
    df: pd.DataFrame,
    role: Literal["products", "farmer"],
    cfg: Config,
) -> pd.DataFrame:
    """Attach canonical size columns (and pack math for farmer) to DataFrame."""
    out = df.copy()
    qty_col = "size_qty" if role == "products" else "pack_size"
    unit_col = "size_unit" if role == "products" else "unit"

    base_qtys: list[float | None] = []
    base_units: list[str | None] = []
    kinds: list[str | None] = []
    sources: list[str] = []
    flags: list[str | None] = []

    delivered_bases: list[float | None] = []
    packs_list: list[float | None] = []
    packs_integrals: list[bool] = []

    cores: list[str] = []
    variants_col: list[list[str]] = []
    fingerprints_col: list[list[str]] = []
    qualifiers_col: list[str] = []
    name_flags_col: list[list[str]] = []
    variant_labels: list[str] = []

    for _, row in out.iterrows():
        raw_name = str(row.get("name") or "")
        size = resolve_size(
            raw_name,
            row.get(qty_col),
            row.get(unit_col),
            cfg,
        )
        base_qtys.append(size.base_qty)
        base_units.append(size.base_unit)
        kinds.append(size.kind)
        sources.append(size.source)
        flags.append(size.flag)

        name_parts = build_name_parts(raw_name, cfg)
        cores.append(name_parts.core)
        variants_col.append(name_parts.variants)
        fingerprints_col.append(name_parts.fingerprints)
        qualifiers_col.append(name_parts.qualifiers)
        name_flags_col.append(name_parts.flags)

        if role == "products":
            v_val = row.get("variant")
            if v_val is None or (isinstance(v_val, float) and math.isnan(v_val)):
                variant_labels.append("")
            else:
                variant_labels.append(str(v_val))

        if role == "farmer":
            delivered_val = _parse_positive_float(row.get("delivered"))
            if delivered_val is None and row.get("delivered") == 0:
                delivered_val = 0.0
            ukey, _, _ = parse_unit_cell(row.get("unit"), cfg)
            d_base: float | None = None
            if delivered_val is not None and ukey is not None:
                d_unit, d_mult = cfg.units[ukey]
                if size.base_unit is None or size.base_unit == d_unit:
                    d_base = delivered_val * d_mult

            pack_base = size.base_qty
            if d_base is not None and pack_base is not None and pack_base > 0:
                p_val = round(d_base / pack_base, 6)
                p_int = abs(p_val - round(p_val)) < 1e-6
            else:
                p_val = None
                p_int = False

            delivered_bases.append(d_base)
            packs_list.append(p_val)
            packs_integrals.append(p_int)

    out["size_base_qty"] = pd.Series(base_qtys, index=out.index, dtype=object)
    out["size_base_unit"] = pd.Series(base_units, index=out.index, dtype=object)
    out["size_kind"] = pd.Series(kinds, index=out.index, dtype=object)
    out["size_source"] = pd.Series(sources, index=out.index, dtype=object)
    out["size_flag"] = pd.Series(flags, index=out.index, dtype=object)
    out["core"] = pd.Series(cores, index=out.index, dtype=object)
    out["variants"] = pd.Series(variants_col, index=out.index, dtype=object)
    out["fingerprints"] = pd.Series(fingerprints_col, index=out.index, dtype=object)
    out["qualifiers"] = pd.Series(qualifiers_col, index=out.index, dtype=object)
    out["name_flags"] = pd.Series(name_flags_col, index=out.index, dtype=object)

    if role == "products":
        out["variant_label"] = pd.Series(variant_labels, index=out.index, dtype=object)

    if role == "farmer":
        out["delivered_base"] = pd.Series(delivered_bases, index=out.index, dtype=object)
        out["packs"] = pd.Series(packs_list, index=out.index, dtype=object)
        out["packs_integral"] = pd.Series(packs_integrals, index=out.index, dtype=bool)

    return out
