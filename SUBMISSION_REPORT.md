# Product Catalogue Sync (`product-sync`): Submission Report

> **How to read this report:** Every claim in this document points to a file, table, or command you can run yourself in the repository. Technical terms are explained in one line the first time they appear.

---

## 1. The Assignment

Every delivery cycle, a **farmer delivery sheet** ([Farmer Extract XL.xls](file:///d:/Projects/internass/Farmer%20Extract%20XL.xls)) arrives with updated prices and delivered quantities. Those updates must be applied to the master **product catalogue** ([Product Details XL.xls](file:///d:/Projects/internass/Product%20Details%20XL.xls)):

- **Overwrite `price` (Sale Price)** and **`mrp_price` (MRP)** with the farmer's values.
- **Add the delivered quantity to `stock`** (cumulative, not an overwrite).
- **Match intelligently** even though product names do not match word-for-word (for example, `Palak` vs `Palak / Spinach - Natural`).
- **Report unmatched items** and **flag ambiguous ones** for human review instead of guessing.
- **Leave everything else untouched:** every other column, row, sheet, and formula in the catalogue workbook must stay identical.
- **Make it reusable** for future delivery cycles and different spreadsheets without rewriting code.

The solution is evaluated on seven criteria: **accuracy**, **matching**, **problem-solving**, **automation**, **error handling**, **code quality**, and **reusability**. Section 7 maps each criterion directly to what was built and how to verify it.

---

## 2. How Our Thinking Evolved

| Stage | Idea | Why it changed |
|---|---|---|
| **First approach** | Compare product names with fuzzy string matching (scoring text similarity from 0 to 100), pick the highest score, and update the row. | Research showed a single wrong match corrupts stock permanently, and some fuzzy scorers (`partial_ratio` / `token_set_ratio`) give 100% to partial names (matching `Rose Apple` 250 g to a 500 g pack, or `Beetroot` to `Beetroot Kanji Drink`). |
| **Revised** | Use a tiered pipeline: exact match → saved aliases → fuzzy match, with pack size as a hard gate and a "needs review" band for borderline scores. | Inspecting the real Excel files revealed format and data traps that a name-only pipeline would crash on or miscalculate. |
| **Settled** | Keep the tiered pipeline, adapted to how the real data behaves: `.xls` files are actually `.xlsx` ZIP archives, sizes live in separate columns (`quantity`/`unit` and `Pack Size`/`Unit`), delivery is in kg while stock counts packs, and names carry noise like `- Natural` and bilingual Hindi labels. | Matches the actual files cell-for-cell and prevents silent inventory errors. |

### Alternatives We Weighed and Why We Didn't Use Them

We evaluated four common approaches before settling on this design:

- **Text embeddings (AI vector similarity):** Turns product names into numeric vectors to match by meaning. We skipped it because it requires model downloads or API calls (breaking offline use), struggles with exact pack-size arithmetic (`250 gm` vs `500 gm`), and is hard to audit when a match goes wrong.
- **Splink / `dedupe` (probabilistic record-linkage libraries):** Built for linking millions of customer or census records using statistical weights. Overkill for an 814-row catalogue against a 9-row delivery sheet, and requires training data before it can run reliably.
- **Excel Power Query:** Great for one-off manual joins inside Excel, but it cannot enforce strict cell-by-cell preservation verification across a workbook, cannot block accidental double-runs on the same file, and cannot run unattended in a test suite.

---

## 3. How We Approached It

We researched how production tools handle messy tabular matching, specifically **RapidFuzz** (fast string similarity), **Power Query** (spreadsheet joins), **Splink** and **dedupe** (record linkage), **OpenRefine** (clustering messy names), and retail SKU-matching systems (using unit/size gates before text scoring).

From that research, we split the problem into **8 independent parts**, researched and tested each part separately, and connected them in a single pipeline:

```
  [Product Details XL.xls]   [Farmer Extract XL.xls]   [config.yaml + aliases.csv]
             \                         /                           |
              v                       v                            |
      1. Loader (format sniff + header mapping)                    |
                         |  raw tables + 1-based row numbers       |
                         v                                         |
      2. Cleaner (numbers, currency, nulls, issue log)             |
                         |  clean tables + Data Issues list        |
                         v                                         |
      3. Attributes (size parsing, name cleaning, pack math)       |
                         |  canonical sizes, fingerprints, packs   |
                         v                                         v
      4. Matcher (Tier 0 ID -> Tier 1 Exact -> Tier 2 Alias -> Tier 3 Fuzzy + Size/Category Gates)
                         |  scored & gated candidate lists
                         v
      5. Resolver (thresholds, margin, 1-to-1 conflict check)
                         |  final decisions (MATCHED / AMBIGUOUS / UNMATCHED)
            +------------+------------+
            |                         |
            v                         v
      6. Updater                7. Reporter
   (writes 3 fields +        (5-sheet report.xlsx +
    verifies every cell)      change_log.csv)
            \                         /
             +-----------+-----------+
                         |
                         v
      8. CLI & Learn Loop (check, run --dry-run, run, learn -> aliases.csv)
```

1. **Loader ([loader.py](file:///d:/Projects/internass/src/product_sync/loader.py)):** Detects the true file format from its magic bytes (the first few bytes of the file, independent of its `.xls` filename), locates the header row, and maps columns using [config.yaml](file:///d:/Projects/internass/config.yaml).
2. **Cleaner ([cleaner.py](file:///d:/Projects/internass/src/product_sync/cleaner.py)):** Strips currency symbols and thousands separators, normalizes blanks, and logs data anomalies (such as sale price exceeding MRP) without dropping rows silently.
3. **Attributes ([attributes.py](file:///d:/Projects/internass/src/product_sync/attributes.py)):** Converts sizes into standard base units (`g`, `ml`, `pcs`), strips noise from product names into sorted token fingerprints, and calculates delivered packs (`delivered_base / pack_base`).
4. **Matcher ([matcher.py](file:///d:/Projects/internass/src/product_sync/matcher.py)):** Scores candidates across four tiers (`ID`, `FINGERPRINT`, `ALIAS`, `FUZZY`) while enforcing hard size and unit-family safety gates.
5. **Resolver ([resolver.py](file:///d:/Projects/internass/src/product_sync/resolver.py)):** Applies confidence thresholds, margin checks, inactive-category locks, and 1-to-1 assignment conflict checks to classify every farmer row as `MATCHED`, `AMBIGUOUS`, or `UNMATCHED`.
6. **Updater ([updater.py](file:///d:/Projects/internass/src/product_sync/updater.py)):** Checks the SHA-256 file fingerprint (a unique cryptographic hash of the farmer file) to prevent double-runs, writes only `price`, `mrp_price`, and `stock` on `MATCHED` rows, and verifies every other cell in the workbook stayed unchanged.
7. **Reporter ([reporter.py](file:///d:/Projects/internass/src/product_sync/reporter.py)):** Writes a 5-sheet review workbook ([report.xlsx](file:///d:/Projects/internass/output/report.xlsx)) and an audit trail ([change_log.csv](file:///d:/Projects/internass/output/change_log.csv)).
8. **CLI & Learn Loop ([cli.py](file:///d:/Projects/internass/src/product_sync/cli.py)):** Exposes `check`, `run` (with `--dry-run` and `--force`), and `learn` (which saves human reviewer choices from `report.xlsx` into [aliases.csv](file:///d:/Projects/internass/aliases.csv) for future runs).

---

## 4. The Solution and Code

**Built with:** Python 3.12 (`pandas`, `openpyxl`, `rapidfuzz`, `scikit-learn`, `scipy`, `numpy`, `pyyaml`, `pytest`), developed in VS Code / Antigravity. Full source code lives in [src/product_sync/](file:///d:/Projects/internass/src/product_sync) and tests in [tests/](file:///d:/Projects/internass/tests).

### Folder Layout

```
internass/
├── config.yaml                  # All sheet names, column aliases, thresholds, unit rules, stock_mode
├── aliases.csv                  # Reviewer-approved name mappings (updated by `learn`)
├── requirements.txt             # Pinned Python dependencies
├── Product Details XL.xls       # Master catalogue (read-only input)
├── Farmer Extract XL.xls        # Farmer delivery extract (read-only input)
├── output/                      # Generated outputs (updated_products.xlsx, report.xlsx, change_log.csv, run_log.json, run.log)
├── src/product_sync/
│   ├── __main__.py              # Allows `python -m product_sync`
│   ├── cli.py                   # CLI commands: `check`, `run`, `learn`
│   ├── config.py                # Loads and validates config.yaml
│   ├── models.py                # Shared dataclasses and exit codes (0..5)
│   ├── loader.py                # Magic-byte format sniffing and header mapping
│   ├── cleaner.py               # Numeric/text cleaning and Data Issues logging
│   ├── attributes.py            # Size parsing, name normalization, pack math
│   ├── matcher.py               # Tier 0..3 matching and size/unit-kind gates
│   ├── resolver.py              # Thresholds, margin, category cap, 1-to-1 conflict pass
│   ├── updater.py               # Cell updates, SHA-256 idempotency, full workbook verification
│   └── reporter.py              # 5-sheet Excel report writer
└── tests/                       # Unit, end-to-end, and real-file golden tests (`expected_9_rows.csv`)
```

### Four Key Code Excerpts

#### 1. Size Check: Why `250 gm` Never Matches `500 gm` ([matcher.py](file:///d:/Projects/internass/src/product_sync/matcher.py#L70-L97))

```python
def gate(f_size: Size, p_size: Size, cfg: Config) -> tuple[Literal["OK", "PARTIAL", "REJECTED"], str | None]:
    if f_size.flag in {"MULTI_QTY", "SIZE_CONFLICT"} or p_size.flag in {"MULTI_QTY", "SIZE_CONFLICT"}:
        return "PARTIAL", "SIZE_CONFLICT"
    f_has, p_has = _has_size(f_size), _has_size(p_size)
    if f_has and p_has:
        if f_size.base_unit == p_size.base_unit:
            if math.isclose(f_size.base_qty, p_size.base_qty, rel_tol=1e-9):
                return "OK", None
            return "REJECTED", "SIZE_MISMATCH"
        if _is_soft_kind_pair(f_size.kind, p_size.kind, cfg):
            return "PARTIAL", "UNIT_KIND_SOFT"
        return "REJECTED", "UNIT_FAMILY_MISMATCH"
    if f_has != p_has:
        return ("PARTIAL", "SIZE_UNCONFIRMED") if cfg.matching.size_policy == "cap_ambiguous" else ("OK", None)
    return "OK", None
```

If both sides have sizes in the same unit family (for example, `250 g` vs `500 g`), any difference immediately returns `REJECTED` (`SIZE_MISMATCH`). Count-vs-mass pairs (like `1 Piece` vs `1 kg`) return `PARTIAL` (`UNIT_KIND_SOFT`), holding the row for human review instead of auto-updating.

#### 2. Name Cleaning ([attributes.py](file:///d:/Projects/internass/src/product_sync/attributes.py#L237-L300))

```python
t = unicodedata.normalize("NFKC", str(raw_name or "")).casefold()
# Save bracketed notes as qualifiers, then strip brackets and embedded sizes
t = _BRACKET_RE.sub(" ", t)
_, spans = extract_quantity(t, cfg)
t = _strip_spans(t, spans).replace(",", " ")
# Drop whole " - segment" made only of noise words (e.g. "- Natural")
segments = _SPACED_DASH_RE.split(t)
t = " ".join(seg for seg in segments if (w := re.findall(r"[^\W_]+", seg)) and not all(x in noise_words for x in w))
# Split "/" synonyms (e.g. "Palak / Spinach"), drop non-Latin tokens & stopwords, sort tokens
raw_parts = t.split("/")[: cfg.matching.max_variants] if cfg.normalize.split_on_slash else [t]
...
fingerprints = [" ".join(sorted(set(v.split()))) for v in variants]
```

This turns `"Palak / Spinach - Natural"` into variants `["palak", "spinach"]` and `"Raw Banana (For Curry) - Natural"` into `["raw banana"]`, while keeping `child_product_name` display-only.

#### 3. Stock Calculation in Packs ([attributes.py](file:///d:/Projects/internass/src/product_sync/attributes.py#L367-L384))

```python
delivered_val = _parse_positive_float(row.get("delivered"))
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
```

Instead of trusting Excel's cached `Count of Pack` formula, the code converts `Delivered Qnty` to base units (`2 kg` → `2000 g`) and divides by `pack_base` (`0.25 kg` → `250 g`), yielding `8` packs.

#### 4. "Nothing Else Changed" Verification ([updater.py](file:///d:/Projects/internass/src/product_sync/updater.py#L106-L140))

```python
def _verify_preservation(original_path: Path, updated_path: Path, intended_writes: set[tuple[str, int, int]]) -> int:
    wb_orig = openpyxl.load_workbook(original_path, data_only=False)
    wb_new = openpyxl.load_workbook(updated_path, data_only=False)
    verified_cells = 0
    if wb_orig.sheetnames != wb_new.sheetnames:
        raise VerificationError(f"Sheet names changed: {wb_orig.sheetnames} -> {wb_new.sheetnames}")
    for sname in wb_orig.sheetnames:
        ws_o, ws_n = wb_orig[sname], wb_new[sname]
        for r in range(1, max(ws_o.max_row or 0, ws_n.max_row or 0) + 1):
            for c in range(1, max(ws_o.max_column or 0, ws_n.max_column or 0) + 1):
                verified_cells += 1
                if (sname, r, c) in intended_writes:
                    continue
                if ws_o.cell(row=r, column=c).value != ws_n.cell(row=r, column=c).value:
                    raise VerificationError(f"Unintended cell modification at {sname}!R{r}C{c}")
    return verified_cells
```

After saving [updated_products.xlsx](file:///d:/Projects/internass/output/updated_products.xlsx), this function re-opens both workbooks and checks every single cell across all sheets. If even one unintended cell differs, it aborts with exit code `5`.

---

## 5. Assumptions and Expectations

### Key Assumptions

1. **No shared ID column:** `product_id` in the catalogue (`MQ==`, `Nw==`, etc.) has no counterpart in the farmer sheet, so matching must rely on cleaned names, sizes, and aliases.
2. **Stock counts sellable packs:** Each catalogue row represents a specific pack size (e.g., `250 gm`, `1 Bundle`, `1 Piece`), and `stock` counts packs on the shelf.
3. **Farmer prices are per pack:** Farmer `Sale Price` and `MRP` apply to one sellable pack (e.g., `55` for a `0.25 kg` pack of Yellow Capsicum, matching the existing catalogue price of `69` / `70`).
4. **Catalogue gaps are real:** Items in the farmer sheet that do not exist in the catalogue (`Cauliflower`, `Lettuce Green`, `Mint Leaves`, `Beetroot Ooty`) must remain `UNMATCHED` rather than being forced onto unrelated rows.

### Expected Result Before Running

Based on our manual audit of all 9 rows in [Farmer Extract XL.xls](file:///d:/Projects/internass/Farmer%20Extract%20XL.xls) against the 814 rows in [Product Details XL.xls](file:///d:/Projects/internass/Product%20Details%20XL.xls) (captured in [expected_9_rows.csv](file:///d:/Projects/internass/tests/golden/expected_9_rows.csv)):

- **3 Matched:** `Palak` (`1 Bundle` → Row 89), `Yellow Capsicum` (`0.25 kg` → Row 517, `250 gm`), and `Raw Banana` (`1 Piece` → Row 527).
- **1 Ambiguous:** `Papaya` (`1 kg` vs catalogue Row 522 `1 Piece`, even though `child_product_name` says `950 - 1050 gm`), held for human confirmation because `kg` vs `Piece` is a `UNIT_KIND_SOFT` cross-family pair.
- **5 Unmatched:** `Cauliflower, 1 pc`, `Lettuce Green`, `Mint Leaves`, `Beetroot Ooty` (not in catalogue; must not match `Kanji Traditional Drink (Beetroot)`), and `Rose Apple` (`0.25 kg` vs catalogue `500 gm` / `1 kg` → `SIZE_MISMATCH`).

### The One Open Decision (`stock = packs` vs literal `delivered`)

If the business defines `stock` in **packs** (`stock_mode: packs`, default in [config.yaml](file:///d:/Projects/internass/config.yaml#L34)), `Yellow Capsicum` (`2 kg` delivered in `0.25 kg` packs) adds **`+8`** (`stock: 0 → 8`). If `stock` were meant as literal **`Delivered Qnty`** (`stock_mode: delivered`), it would add **`+2`** (`stock: 0 → 2`). `Palak` (`+45`) and `Raw Banana` (`+4`) are identical under both modes because their pack size is `1`. Switching between the two requires changing one word in [config.yaml](file:///d:/Projects/internass/config.yaml#L34) (`packs` ↔ `delivered`).

---

## 6. Running It and the Output

All commands run from `d:\Projects\internass` in Windows PowerShell with `$env:PYTHONPATH = "src"`.

### Commands in Order

1. **Inspect inputs (read-only):**
   ```powershell
   $env:PYTHONPATH = "src"
   python -m product_sync check --products "Product Details XL.xls" --farmer "Farmer Extract XL.xls"
   ```
   **What it does:** Sniffs file formats, detects sheets and header rows, and prints mapped column indices without writing any files.
   **What you see:**
   ```text
   Products: format=xlsx, sheet='Products', header_row=1, rows=814
     columns={'name': 2, 'variant': 3, 'sale_price': 5, 'mrp': 6, 'stock': 7, 'size_qty': 8, 'size_unit': 9, 'item_code': 4, 'product_id': 1, 'category': 11}
   Farmer:   format=xlsx, sheet='Product Orders', header_row=1, rows=9
     columns={'name': 1, 'category': 2, 'delivered': 4, 'unit': 5, 'pack_size': 7, 'sale_price': 9, 'mrp': 10}
   ```

2. **Dry run (preview without modifying the catalogue):**
   ```powershell
   python -m product_sync run --products "Product Details XL.xls" --farmer "Farmer Extract XL.xls" --dry-run
   ```
   **What it does:** Runs the full matching, resolution, and reporting pipeline and writes `report.xlsx` and `run.log`, without writing `updated_products.xlsx` or recording the run in `run_log.json`.
   **What you see:** `INFO Sync complete: matched=3 ambiguous=1 unmatched=5 verified_cells=11452` (plus a `PRESERVATION_WARNING` noting `openpyxl` drops unmodelled ZIP parts `xl/metadata` and `xl/sharedStrings.xml` on save).

3. **Full run (apply updates and generate audit files):**
   ```powershell
   python -m product_sync run --products "Product Details XL.xls" --farmer "Farmer Extract XL.xls"
   ```
   **What it does:** Writes [updated_products.xlsx](file:///d:/Projects/internass/output/updated_products.xlsx), [report.xlsx](file:///d:/Projects/internass/output/report.xlsx), [change_log.csv](file:///d:/Projects/internass/output/change_log.csv), [run_log.json](file:///d:/Projects/internass/output/run_log.json), and [run.log](file:///d:/Projects/internass/output/run.log).
   **What you see:** `INFO Sync complete: matched=3 ambiguous=1 unmatched=5 verified_cells=11452` (exit code `0`).

4. **Safety re-run (idempotency check):**
   ```powershell
   python -m product_sync run --products "Product Details XL.xls" --farmer "Farmer Extract XL.xls"
   ```
   **What it does:** Computes the SHA-256 hash of `Farmer Extract XL.xls` (`00a7616f...`), finds it already recorded in [run_log.json](file:///d:/Projects/internass/output/run_log.json), and refuses to re-apply stock.
   **What you see:** `Already applied: Farmer file (sha256=00a7616fd30d...) was already applied. Use --force to re-apply.` (returns `EXIT_ALREADY_APPLIED = 4`).

### Results Table (from [report.xlsx](file:///d:/Projects/internass/output/report.xlsx) and [change_log.csv](file:///d:/Projects/internass/output/change_log.csv))

#### Updated Rows (`MATCHED`: 3 rows)

| Farmer Row | Farmer Item | Cat. Row | Catalogue Product (`size`) | Tier / Score | Sale Price (Before → After) | MRP (Before → After) | Stock (Before → After) |
|---:|---|---:|---|---|---:|---:|---:|
| 3 | `Palak` (`1 Bundle`, 45) | 89 | `Palak / Spinach - Natural` (`1 Bundle`) | `FINGERPRINT` / 100 | `29 → 29` | `30 → 30` | `990 → 1035` (`+45`) |
| 4 | `Yellow Capsicum` (`0.25 kg`, 2 kg) | 517 | `Yellow Capsicum - Natural ` (`250 gm`) | `FINGERPRINT` / 100 | `69 → 55` | `70 → 55` | `0 → 8` (`+8` packs) |
| 7 | `Raw Banana` (`1 Piece`, 4) | 527 | `Raw Banana (For Curry) - Natural` (`1 Piece`) | `FINGERPRINT` / 100 | `25 → 21` | `25 → 25` | `1 → 5` (`+4`) |

#### Ambiguous Row (`AMBIGUOUS`: 1 row)

| Farmer Row | Farmer Item (`size`) | Reason | Best Candidate (Cat. Row) | Score |
|---:|---|---|---|---:|
| 8 | `Papaya` (`1 kg`) | `UNIT_KIND_SOFT` (`kg` vs `Piece`) | Row 522: `Papaya` (`1 Piece`) | 100 |

#### Unmatched Rows (`UNMATCHED`: 5 rows)

| Farmer Row | Farmer Item (`size`) | Reason(s) | Closest Catalogue Candidate (Score) |
|---:|---|---|---|
| 2 | `Cauliflower, 1 pc` (`1 Piece`) | `BELOW_REVIEW` | `Banana Flower` (53) |
| 5 | `Lettuce Green` (`1 Bundle`) | `BELOW_REVIEW, CATEGORY_REVIEW_ONLY` | `Green Grapes - Natural` (46.5) |
| 6 | `Mint Leaves` (`1 Bundle`) | `BELOW_REVIEW, CATEGORY_REVIEW_ONLY` | `Mango Leaves (Puja) (OFFER 1 rs)` (72.8) |
| 9 | `Beetroot Ooty` (`0.5 kg`) | `BELOW_REVIEW` | `Neem Sticks/Datman - Natural Tooth brush` (35.9) |
| 10 | `Rose Apple` (`0.25 kg`) | `SIZE_MISMATCH, CATEGORY_REVIEW_ONLY` | `Rose Apple/Panneer - Natural` (100, blocked by `500 gm`/`1 kg` size gate) |

### Independent Verification

Running `_verify_preservation` in [updater.py](file:///d:/Projects/internass/src/product_sync/updater.py#L106-L140) checked **11,452 cells** across `Products` (`818 rows × 14 columns = 11,452` cells). Only the 9 intended cells (`price`, `mrp_price`, `stock` on rows 89, 517, and 527) were modified; `Row 518` (`Yellow Capsicum - Natural `, `500 gm`) and all other 11,443 cells were verified identical (`verification_result: PASSED` in [report.xlsx](file:///d:/Projects/internass/output/report.xlsx) `Summary` sheet).

---

## 7. How It Meets the Criteria

| Criterion | What We Did | Where the Proof Is |
|---|---|---|
| **Accuracy** | Zero wrong auto-matches; `Yellow Capsicum` `250 gm` updated Row 517 while Row 518 (`500 gm`) stayed untouched; `Rose Apple` (`0.25 kg`) blocked from `500 gm`/`1 kg`. | `Updated` & `Unmatched` sheets in [report.xlsx](file:///d:/Projects/internass/output/report.xlsx); [expected_9_rows.csv](file:///d:/Projects/internass/tests/golden/expected_9_rows.csv) |
| **Matching** | 4-tier pipeline (`ID` → `FINGERPRINT` → `ALIAS` → `FUZZY` blend of `token_sort_ratio` + char TF-IDF) with size, unit-family, and `Not Used` category gates. | [matcher.py](file:///d:/Projects/internass/src/product_sync/matcher.py), [resolver.py](file:///d:/Projects/internass/src/product_sync/resolver.py), [test_matcher.py](file:///d:/Projects/internass/tests/test_matcher.py) |
| **Problem-solving** | Solved `.xls`-named OOXML files, structured size columns, dirty `250gm` cells, Hindi variant labels, and kg-to-pack stock conversion. | [loader.py](file:///d:/Projects/internass/src/product_sync/loader.py), [attributes.py](file:///d:/Projects/internass/src/product_sync/attributes.py), [EXCEL_AUDIT.md](file:///d:/Projects/internass/unused/EXCEL_AUDIT.md) |
| **Automation** | Single CLI (`check`, `run`, `learn`), `--dry-run` preview, SHA-256 idempotency ledger, and automated test suite. | [cli.py](file:///d:/Projects/internass/src/product_sync/cli.py), [run_log.json](file:///d:/Projects/internass/output/run_log.json), `pytest -q` (`112 passed`) in [tests/](file:///d:/Projects/internass/tests) |
| **Error handling** | Clean exit codes (`0`–`5`), `Data Issues` sheet logging (`TRAILING_BLANK_ROWS`, `CATALOGUE_SALE_GT_MRP`), and `PRESERVATION_WARNING` for dropped ZIP metadata. | [models.py](file:///d:/Projects/internass/src/product_sync/models.py#L9-L14), `Data Issues` sheet in [report.xlsx](file:///d:/Projects/internass/output/report.xlsx), [run.log](file:///d:/Projects/internass/output/run.log) |
| **Code quality** | Modular 10-file package with typed dataclasses, pure functions per stage, and dedicated unit + end-to-end + golden tests. | [src/product_sync/](file:///d:/Projects/internass/src/product_sync), [tests/](file:///d:/Projects/internass/tests) |
| **Reusability** | Sheet names, column aliases, thresholds, stopwords, noise words, unit multipliers, and `stock_mode` all live in [config.yaml](file:///d:/Projects/internass/config.yaml); reviewer decisions persist in [aliases.csv](file:///d:/Projects/internass/aliases.csv). Switching to a new spreadsheet or `delivered` mode requires zero code edits. | [config.yaml](file:///d:/Projects/internass/config.yaml), [aliases.csv](file:///d:/Projects/internass/aliases.csv), [test_config.py](file:///d:/Projects/internass/tests/test_config.py) |

---

## 8. What I'm Confident In (and Known Limits)

### Backed Claims

- **0 wrong matches on the supplied files:** All 3 auto-updates (`Palak`, `Yellow Capsicum 250 gm`, `Raw Banana`) match the manual audit, while the size gate blocked `Rose Apple` (`250 gm` vs `500 gm`/`1 kg`) and held `Papaya` (`1 kg` vs `1 Piece`) for review.
- **Nothing outside the three fields changed:** `_verify_preservation` checked all `11,452` cells in `updated_products.xlsx` against `Product Details XL.xls` and passed with 0 stray diffs.
- **Reruns cannot double-add stock:** Re-running the same farmer file exits with code `4` (`AlreadyAppliedError`) unless `--force` is explicitly passed.
- **Bad data is logged, not silently dropped:** 3 trailing blank rows and 2 catalogue rows where `price > mrp_price` (Rows 520 and 776) are recorded in the `Data Issues` sheet.
- **Runs from config changes only:** Sheet names, column headers, unit tables, thresholds, and `stock_mode` are all driven by [config.yaml](file:///d:/Projects/internass/config.yaml).

### Known Limits

- **Small real-world sample:** The supplied farmer extract has 9 rows; while synthetic 25+ row end-to-end tests in [test_e2e.py](file:///d:/Projects/internass/tests/test_e2e.py) cover broader cases, larger real deliveries may expose new edge cases.
- **Thresholds may need re-tuning:** `auto_threshold` (`88`), `review_threshold` (`75`), and `margin` (`6`) work cleanly here but should be calibrated if future catalogues have many near-identical SKU names.
- **Unlinked synonyms need aliases:** Cross-language or regional names not joined by `/` (e.g., `Bhindi` vs `Okra`) will not auto-match until a reviewer records them once via `learn` into [aliases.csv](file:///d:/Projects/internass/aliases.csv).
