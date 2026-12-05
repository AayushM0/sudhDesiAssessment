# Product Catalogue Sync (`product-sync`)

An offline, deterministic Python CLI that updates **Sale Price**, **MRP**, and additive **Stock** in an e-commerce Product Catalogue Excel from a Farmer Delivery Extract Excel, with zero false auto-matches and full cell-by-cell preservation verification.

---

## 1. The Problem

Each delivery cycle, a **Farmer Extract Excel** arrives with updated prices and delivered quantities that must be applied to the master **Product Excel**:
- **Sale Price** (`price`): overwrite with the farmer value.
- **MRP** (`mrp_price`): overwrite with the farmer value.
- **Stock** (`stock`): add the delivered quantity to existing stock.

A plain Excel lookup (`VLOOKUP` / exact join) fails because:
1. **Product names do not match literally:** The catalogue uses formats like `Palak / Spinach - Natural`, `Raw Banana (For Curry) - Natural`, and bilingual Hindi/English labels (`Desi Cow Fresh A2 Milk (देसी गाय दूध)`), while the farmer sheet uses short names (`Palak`, `Raw Banana`, `Cauliflower, 1 pc`).
2. **Wrong matches corrupt inventory:** Because stock is additive and irreversible, matching `Yellow Capsicum` (`250 gm`) to the `500 gm` SKU (or matching `Rose Apple` `250 gm` to `500 gm`) silently corrupts stock and pricing.
3. **Hidden file & data traps:** Both supplied `.xls` files are actually OOXML (`.xlsx` ZIP) files with a `.xls` extension (`openpyxl` rejects `.xls` by filename), size lives in separate `quantity`/`unit` and `Pack Size`/`Unit` columns (plus dirty cells like `unit="250gm"`), and the farmer sheet delivers in bulk (`2 kg` at `0.25 kg` pack size = `8` packs).

**Core principle:** *Precision over recall.* Anything doubtful, cross-unit, or contested is held back for human review (`Ambiguous` / `Unmatched`) rather than silently guessed.

---

## 2. The Approach & Architecture

```mermaid
flowchart LR
    P["Product Details XL.xls<br/>(read-only)"] --> L["1. Loader<br/>magic-byte sniff + headers"]
    F["Farmer Extract XL.xls<br/>(read-only)"] --> L
    C["config.yaml + aliases.csv"] --> M["4. Matcher<br/>Tier 0..3 + Size/Category Gates"]
    L --> CL["2. Cleaner<br/>numbers, nulls, issues"]
    CL --> A["3. Attributes<br/>size, name parts, pack math"]
    A --> M
    M --> R["5. Resolver<br/>thresholds, margin, 1-to-1 conflict"]
    R -->|decisions only| U["6. Updater<br/>cell writes + full verification"]
    U --> OUT["updated_products.xlsx<br/>change_log.csv + run_log.json"]
    R --> REP["7. Reporter<br/>report.xlsx (5 sheets)"]
    U --> REP
```

### Pipeline Stages
1. **Format & Header Detection ([loader.py](file:///d:/Projects/internass/src/product_sync/loader.py)):** Sniffs magic bytes (`PK\x03\x04` → copies to temp `.xlsx` so `openpyxl` loads `.xls`-named OOXML cleanly; `D0 CF 11 E0` → `xlrd`/LibreOffice fallback). Matches headers exact-first, then `token_sort_ratio` (never `WRatio`/`partial_ratio` so `price` never claims `mrp_price`), drops trailing blank rows, and preserves 1-based Excel `row_id`.
2. **Cleaning ([cleaner.py](file:///d:/Projects/internass/src/product_sync/cleaner.py)):** Reads cells as raw objects (`dtype=object`), strips currency symbols (`₹`, `Rs`, `$`) and Indian thousands grouping (`1,23,456`), handles blanks/negatives, and logs `CATALOGUE_SALE_GT_MRP` / `SALE_GT_MRP` / `NAME_BLANK` issues.
3. **Attributes & Pack Math ([attributes.py](file:///d:/Projects/internass/src/product_sync/attributes.py)):**
   - **Size resolution:** Uses structured `quantity`+`unit` / `Pack Size`+`Unit` first, with unbracketed name-embedded size as fallback/cross-check (ignoring bracketed promo notes like `(Rs 799 / 5 kg)`). Parses dirty unit cells (`250gm`) without double-multiplying.
   - **Name model:** Strips bracketed Hindi/promo notes into `qualifiers`, drops `- Natural` noise segments, splits `/` synonyms into variant terms (`Palak / Spinach` → `["palak", "spinach"]`), removes stopwords, and builds sorted token fingerprints. `child_product_name` is kept strictly as a display-only `variant_label`.
   - **Pack math:** Computes `packs = delivered_base ÷ pack_base` directly instead of trusting the `Count of Pack` Excel formula.
4. **Tiered Matching & Safety Gates ([matcher.py](file:///d:/Projects/internass/src/product_sync/matcher.py)):**
   - **Tier 0 (`ID`):** Shared normalized `id` column (`score=100`).
   - **Tier 1 (`FINGERPRINT`):** Exact variant fingerprint + equal/absent canonical size (`score=100`).
   - **Tier 2 (`ALIAS`):** Reviewer-confirmed pairs from [aliases.csv](file:///d:/Projects/internass/aliases.csv) (`score=95`, logs `ALIAS_GATE_OVERRIDE` if size differs).
   - **Tier 3 (`FUZZY`):** Character n-gram TF-IDF (`char_wb`, `(2,3)`) + `rapidfuzz.fuzz.token_sort_ratio` blend (`0.7 * fuzz + 0.3 * tfidf`), gated **before** top-K selection. *Never uses `token_set_ratio` or `partial_ratio` as primary scorer.*
   - **Unit-Kind Gate:** Same unit & equal qty → `OK`; different qty (`250g` vs `500g`) → `REJECTED` (`SIZE_MISMATCH`); mass↔volume → `REJECTED` (`UNIT_FAMILY_MISMATCH`); `count`↔`mass` (`Piece` vs `kg`) → `PARTIAL` (`UNIT_KIND_SOFT`, review-only).
5. **Resolution & Conflict Pass ([resolver.py](file:///d:/Projects/internass/src/product_sync/resolver.py)):** Enforces `auto_threshold` (`88`), `review_threshold` (`75`), `margin` (`6`), `Not Used` category capping (`CATEGORY_REVIEW_ONLY`), fractional-pack and duplicate-row guards, and `scipy.optimize.linear_sum_assignment` 1-to-1 conflict detection (`PRODUCT_CONTESTED`, `REASSIGNED`), followed by a row-count reconciliation assertion.
6. **Preservation-Verified Update & Reporting ([updater.py](file:///d:/Projects/internass/src/product_sync/updater.py), [reporter.py](file:///d:/Projects/internass/src/product_sync/reporter.py)):**
   - Copies the input workbook (never `data_only=True` on Products), updates only `price`, `mrp_price`, and `stock` on `MATCHED` rows (skipping formula target cells), and verifies **every single cell across all sheets** (`11,452` cells) against unintended edits.
   - Enforces SHA-256 idempotency via `run_log.json` (exit code `4` on repeat runs unless `--force`) and reports dropped ZIP parts (`xl/metadata`) as `PRESERVATION_WARNING`.

---

## 3. Input, Output & Real-Data Results

### Inputs
- **[Product Details XL.xls](file:///d:/Projects/internass/Product%20Details%20XL.xls):** `Products` sheet, **814** non-empty product rows (+ 3 trailing blank rows), 14 columns (`product_id`, `parent_product_name`, `child_product_name`, `item_code`, `price`, `mrp_price`, `stock`, `quantity`, `unit`, `type`, `Category`, `Sub-category`, `Brand`, `Status`).
- **[Farmer Extract XL.xls](file:///d:/Projects/internass/Farmer%20Extract%20XL.xls):** `Product Orders` sheet, **9** delivery rows, 10 columns (`Product name`, `Product Category`, `Ordered Quantity`, `Delivered Qnty`, `Unit`, `Cost Price`, `Pack Size`, `Count of Pack`, `Sale Price`, `MRP`).

### Outputs (written to `output/`, and committed in `submission/`)
- `updated_products.xlsx`: Updated catalogue with only the 3 matched SKUs modified (`11,452` cells verified).
- `report.xlsx`: 5 sheets: `Summary`, `Updated`, `Ambiguous` (with `Reviewer choice (product row)` column for `learn`), `Unmatched` (with best candidate & size-rejected candidate), and `Data Issues`.
- `change_log.csv`, `run_log.json` (idempotency ledger), and `run.log`.

### Real-File Results (3 Matched, 1 Ambiguous, 5 Unmatched)
| Farmer Row | Farmer Item | Status | Catalogue Row | Details |
|---|---|---|---|---|
| 2 | `Cauliflower, 1 pc` | `UNMATCHED` | - | Not in catalogue (`BELOW_REVIEW`) |
| 3 | `Palak` (`1 Bundle`, 45) | `MATCHED` | **89** (`Palak / Spinach - Natural`) | Tier 1 `FINGERPRINT`, stock `990 → 1035` |
| 4 | `Yellow Capsicum` (`0.25 kg`, 2 kg) | `MATCHED` | **517** (`Yellow Capsicum - Natural `, `250 gm`) | Tier 1 `FINGERPRINT`, stock `0 → 8` (`packs`), price `69 → 55`, MRP `70 → 55`; Row 518 (`500 gm`) untouched |
| 5 | `Lettuce Green` | `UNMATCHED` | - | Not in catalogue (`BELOW_REVIEW`) |
| 6 | `Mint Leaves` | `UNMATCHED` | - | Not in catalogue (`BELOW_REVIEW`) |
| 7 | `Raw Banana` (`1 Piece`, 4) | `MATCHED` | **527** (`Raw Banana (For Curry) - Natural`) | Tier 1 `FINGERPRINT`, stock `1 → 5`, price `25 → 21` |
| 8 | `Papaya` (`1 kg`, 5) | `AMBIGUOUS` | **522** (`Papaya`, `1 Piece`) | `UNIT_KIND_SOFT` (`kg` vs `Piece`), held for human review |
| 9 | `Beetroot Ooty` (`0.5 kg`) | `UNMATCHED` | - | Not in catalogue; safely avoided `Kanji Traditional Drink (Beetroot)` |
| 10 | `Rose Apple` (`0.25 kg`) | `UNMATCHED` | - | `SIZE_MISMATCH` against Rows 68/69 (`500 gm` / `1 kg`) |

---

## 4. Assumptions, Design Decisions & Things Kept in Mind

1. **Stock Basis: `packs` vs `delivered` (Decision D1):** Catalogue `stock` counts sellable SKU packs (`250 gm`, `1 Bundle`, `1 Piece`), and farmer `Sale Price`/`MRP` are per pack. In `stock_mode: packs` (default), `Yellow Capsicum` (`2 kg` delivered in `0.25 kg` packs) adds **`8`** packs. Passing `--stock-mode delivered` (or changing one line in `config.yaml`) switches to literal `Delivered Qnty` (`+2`).
2. **Variant Labels Stay Display-Only:** `child_product_name` contains Hindi labels (`आधा किलो`, `ढाई सौ ग्राम`) and weight ranges (`450-550 gm`) that would dilute text scores; keeping it display-only and gating on structured `quantity`/`unit` separates SKUs cleanly.
3. **Inactive Categories Protected:** 374 catalogue rows belong to `Category = "Not Used"`. `review_only_categories: ["Not Used"]` ensures those rows never auto-update.
4. **No Silent Reruns:** Applying the same farmer file twice exits with code `4` unless `--force` is explicitly passed.
5. **Known Limitations:**
   - `openpyxl` drops unmodelled XML parts (`xl/metadata`, `xl/sharedStrings.xml` rewrite) when saving; `updater.py` surfaces this as `PRESERVATION_WARNING` while proving 0 cell/formula diffs.
   - Regional/cross-language synonyms not linked by `/` (e.g. `Bhindi` vs `Okra`) are not guessed; record them once via `learn` into [aliases.csv](file:///d:/Projects/internass/aliases.csv).

---

## 5. Setup, Commands & Testing

### Prerequisites & Install
- Python **3.11+** (tested on Python 3.12)
- Install dependencies:
  ```powershell
  pip install -r requirements.txt
  ```

### Step-by-Step Usage (Windows PowerShell)
```powershell
$env:PYTHONPATH = "src"

# 1. Inspect format, sheet detection, and column mapping (read-only)
python -m product_sync check --products "Product Details XL.xls" --farmer "Farmer Extract XL.xls"

# 2. Dry run (generates report.xlsx & run.log without writing updated_products.xlsx)
python -m product_sync run --products "Product Details XL.xls" --farmer "Farmer Extract XL.xls" --dry-run

# 3. Full run (writes output/updated_products.xlsx, report.xlsx, change_log.csv, run_log.json)
python -m product_sync run --products "Product Details XL.xls" --farmer "Farmer Extract XL.xls"

# 4. Optional: learn reviewer choices from output/report.xlsx (Ambiguous sheet) into aliases.csv
python -m product_sync learn --report "output/report.xlsx" --aliases "aliases.csv"
```
*On Linux/macOS, prefix commands with `PYTHONPATH=src`.*

### Exit Codes
- `0` Success · `1` Unexpected/reconciliation error · `2` Config error · `3` Input/header error · `4` Already applied (idempotency) · `5` Verification failed

### Automated Tests & Coverage
```powershell
pytest --cov=product_sync --cov-report=term-missing -v
```
- **112/112 tests pass**, including unit tests per module, synthetic ≥ 25-row E2E ([test_e2e.py](file:///d:/Projects/internass/tests/test_e2e.py)), and real-file golden verification ([test_golden.py](file:///d:/Projects/internass/tests/test_golden.py)).
- Core module coverage: `attributes.py` **93%**, `cleaner.py` **89%**, `matcher.py` **94%**, `resolver.py` **96%**, `updater.py` **95%**.

---

## 6. Repository Map

| Path | Purpose |
|---|---|
| [src/product_sync/](file:///d:/Projects/internass/src/product_sync) | Core package (`cli`, `config`, `loader`, `cleaner`, `attributes`, `matcher`, `resolver`, `updater`, `reporter`, `models`) |
| [tests/](file:///d:/Projects/internass/tests) | Unit, E2E, and real-file golden test suites + [tests/golden/expected_9_rows.csv](file:///d:/Projects/internass/tests/golden/expected_9_rows.csv) |
| [submission/](file:///d:/Projects/internass/submission) | Generated deliverables (`updated_products.xlsx`, `report.xlsx`, `change_log.csv`) |
| [config.yaml](file:///d:/Projects/internass/config.yaml) | All sheet names, column aliases, thresholds, unit multipliers, noise words, and `stock_mode` |
| [aliases.csv](file:///d:/Projects/internass/aliases.csv) | Persistent reviewer-approved name mappings |
| [requirements.txt](file:///d:/Projects/internass/requirements.txt) & [pyproject.toml](file:///d:/Projects/internass/pyproject.toml) | Dependencies and pytest configuration |
