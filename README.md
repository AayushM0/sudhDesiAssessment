# Product Catalogue Sync (`product-sync`)

Automated, preservation-verified pipeline for syncing farmer delivery extracts (`Farmer Extract XL.xls`) into a master product catalogue (`Product Details XL.xls`).

## Problem & Approach

Farmer extracts and master product catalogues differ in naming conventions (slash synonyms, bracketed notes, Hindi/non-Latin labels, typos), pack-size representations (`1 Kg` vs `1000 gm`, embedded units like `250gm`), and file packaging (`.xls`-named OOXML workbooks). Unchecked fuzzy matching risks updating the wrong SKU or corrupting unrelated sheets, formulas, and formatting.

`product-sync` solves this with a 4-tier matching pipeline, size/unit-kind safety gates, 1-to-1 conflict resolution, and post-write cell-by-cell preservation verification:

1. **Format & Header Detection (`loader.py`)**: Sniffs file magic bytes (handles `.xls`-named OOXML, `.xlsx`, `.xlsm`, and legacy BIFF `.xls` via `xlrd`), locates headers within the first 15 rows, and drops trailing blank rows.
2. **Cleaning & Attribute Extraction (`cleaner.py`, `attributes.py`)**: Normalizes currency/comma-formatted numbers, flags `CATALOGUE_SALE_GT_MRP` and `UNIT_CELL_HAS_NUMBER`, computes canonical base sizes (`g`, `ml`, `pcs`, `bundle`, `punnet`) and farmer pack counts (`packs = delivered / pack_size`), and extracts normalized name variants and word-order-invariant fingerprints.
3. **Tiered Matching (`matcher.py`)**:
   - **Tier 0 (`ID`)**: Exact normalized match on shared `id` column (`score=100`).
   - **Tier 1 (`FINGERPRINT`)**: Exact variant fingerprint + equal/absent canonical size (`score=100`).
   - **Tier 2 (`ALIAS`)**: Learned `(farmer_name, product_name)` pairs from `aliases.csv` (`score=alias_score_cap=95`). Bypasses size gate with `ALIAS_GATE_OVERRIDE` warning if sizes would otherwise reject.
   - **Tier 3 (`FUZZY`)**: Character n-gram TF-IDF (`char_wb`, `(2, 3)`) + `rapidfuzz` `token_sort_ratio` blend (`0.7 * fuzz + 0.3 * tfidf`) filtered by the size/unit-kind gate.
4. **Safety Gates & 1-to-1 Resolution (`matcher.py`, `resolver.py`)**:
   - Same unit family & equal base quantity → `OK`; different quantity → `REJECTED` (`SIZE_MISMATCH`); incompatible families (e.g., mass vs volume) → `REJECTED` (`UNIT_FAMILY_MISMATCH`); soft cross-kind pairs (`count` vs `mass`, e.g., `Papaya` 1 Piece vs 1 kg) → `PARTIAL` (`UNIT_KIND_SOFT`, capped to `AMBIGUOUS`).
   - Applies thresholds (`auto_threshold`, `review_threshold`, `margin`), duplicate-catalogue/duplicate-farmer guards, and `scipy.optimize.linear_sum_assignment` over `MATCHED` rows.
5. **Preservation-Verified Update & Reporting (`updater.py`, `reporter.py`)**:
   - Updates only `sale_price`, `mrp`, and `stock` on `MATCHED` rows, skipping formula cells (`TARGET_IS_FORMULA`).
   - Verifies cell-by-cell across all sheets that **0 unintended cells** changed (`VerificationError` on any mismatch) and tracks SHA-256 idempotency in `.applied.json` (exit code `4` on repeat runs unless `--force`).
   - Emits `updated_products.xlsx`, `report.xlsx` (`Summary`, `Updated`, `Ambiguous`, `Unmatched`, `Data Issues`), and `change_log.csv`.

## Tools & Stack

- Python 3.11+
- `openpyxl`, `xlrd` (workbook I/O & preservation)
- `pandas`, `numpy` (tabular cleaning & vectorization)
- `scikit-learn` (`TfidfVectorizer`), `rapidfuzz` (`token_sort_ratio`), `scipy` (`linear_sum_assignment`)
- `PyYAML` (config), `pytest` / `pytest-cov` (testing)

## Setup & Execution

```bash
pip install -r requirements.txt
# Optional editable install (if setuptools is installed):
# pip install -e .
```

### Commands

```bash
# 1. Inspect workbooks and column mapping (writes nothing)
PYTHONPATH=src python -m product_sync check --products "Product Details XL.xls" --farmer "Farmer Extract XL.xls"

# 2. Run full sync (dry-run or live)
PYTHONPATH=src python -m product_sync run --products "Product Details XL.xls" --farmer "Farmer Extract XL.xls" --dry-run
PYTHONPATH=src python -m product_sync run --products "Product Details XL.xls" --farmer "Farmer Extract XL.xls" --out output

# 3. Ingest reviewer choices from report.xlsx (Ambiguous sheet) into aliases.csv
PYTHONPATH=src python -m product_sync learn --report output/report.xlsx --aliases aliases.csv
```

### Exit Codes

- `0`: Success
- `2`: Configuration error
- `3`: Input workbook/sheet/column error
- `4`: Farmer file already applied (idempotency guard; override with `--force`)
- `5`: Post-update preservation verification failure

## Stock Mode (Decision D1)

Configured via `stock.stock_mode` in `config.yaml`:
- `packs` (default): Adds `packs = delivered / pack_size` to `stock` (e.g., `Yellow Capsicum` `2 kg` delivered at `0.25 kg` pack size = `8` packs added). Rows with missing `pack_size` or fractional pack counts are routed to `Ambiguous` (`PACK_SIZE_MISSING` / `PACK_COUNT_FRACTIONAL`).
- `delivered`: Adds raw `delivered` quantity directly to `stock` (e.g., `Yellow Capsicum` adds `2`).

## Calibrated Thresholds & Golden 9-Row Results

Calibrated in `config.yaml`:
- `auto_threshold: 88`
- `review_threshold: 75`
- `margin: 6`
- `alias_score_cap: 95`
- `blend: {fuzz: 0.7, tfidf: 0.3}`

Running against the real assignment files (`Product Details XL.xls` + `Farmer Extract XL.xls`) yields **3 matched, 1 ambiguous, 5 unmatched** with **0 unintended cell changes**:

| Farmer Row | Farmer Name | Status | Product Row | Notes |
|---|---|---|---|---|
| 2 | Cauliflower, 1 pc | `UNMATCHED` | — | `BELOW_REVIEW` |
| 3 | Palak | `MATCHED` | 89 | `FINGERPRINT`, stock `990 -> 1035` |
| 4 | Yellow Capsicum | `MATCHED` | 517 | `FINGERPRINT`, stock `0 -> 8` (`packs`) / `0 -> 2` (`delivered`) |
| 5 | Lettuce Green | `UNMATCHED` | — | `BELOW_REVIEW` |
| 6 | Mint Leaves | `UNMATCHED` | — | `BELOW_REVIEW` |
| 7 | Raw Banana | `MATCHED` | 527 | `FINGERPRINT`, stock `1 -> 5` |
| 8 | Papaya | `AMBIGUOUS` | — | `UNIT_KIND_SOFT` (1 kg vs Row 522 `1 Piece`) |
| 9 | Beetroot Ooty | `UNMATCHED` | — | `BELOW_REVIEW` |
| 10 | Rose Apple | `UNMATCHED` | — | `SIZE_MISMATCH` (250g vs 500g / 1 kg) |

## Known Limitations

- **`xl/metadata` part-diff warning**: `openpyxl` drops `xl/metadata.xml` when re-saving OOXML workbooks that contain dynamic array metadata; `updater.py` detects this via zip-part diffing and records `PRESERVATION_WARNING: dropped zip parts: xl/metadata.xml` while still verifying all cell values/formulas.
- **Mislabeled `.xls` inputs**: `Product Details XL.xls` and `Farmer Extract XL.xls` are OOXML zip files with a `.xls` extension; `loader.py` sniffs magic bytes and `updater.py` writes valid OOXML to `updated_products.xlsx`.
- **Regional synonyms**: Cross-language or regional synonyms (e.g., `Bhindi` vs `Okra`) are not guessed automatically; once a reviewer records a choice in `report.xlsx` (`Ambiguous` sheet) and runs `learn`, future runs resolve them via `aliases.csv` (Tier 2).

## Running Tests

```bash
pytest --cov=product_sync --cov-report=term-missing -v
```
