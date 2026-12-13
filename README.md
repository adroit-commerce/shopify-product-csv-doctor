**Spec Project: built and tested locally on synthetic data. Not client work; no real store, brand or customer data was used.**

# Shopify Bulk Product & Variant CSV Doctor (Anti-Excel Corruption)

A command-line checker for Shopify product CSV files. It finds the damage a spreadsheet causes (barcodes turned into `8.90123E+11`, lost leading zeros, sizes turned into dates), the mistakes that make Shopify reject or misread an import (duplicate variants, mixed header templates, `Category` vs `Product category`), and the change that quietly breaks integrations: option values that differ from the store's current export, which on an overwrite import replaces variant IDs.

It applies only safe formatting fixes and lists every one of them. Everything else is reported, never "corrected".

Python 3.13 standard library only. No packages to install.

## The problem it solves

A merchant exports products, opens the file in Excel, edits prices, saves, and imports. What can go wrong:

- A 12-digit UPC becomes `8.90123E+11`. Six digits are gone and cannot be recovered from that file.
- `012345678905` becomes `12345678905`. Google and Shopify now see a different barcode.
- A sock size `9-11` becomes `11-Sep`.
- Two rows end up with the same handle and the same Option1/2/3 values. Shopify stops with "options are not unique".
- A column named `Category` is imported as a **collection**, not as the taxonomy category.
- Someone renames `Navy` to `Midnight` and imports with "Overwrite products with matching handles". Shopify deletes the old variant ID and creates a new one; apps, feeds and links that stored the old ID can stop matching.
- The file is over 15 MB, and a CSV import cannot be cancelled once it starts.

The doctor catches these before the import, with row numbers.

## Quick start

```
python csv_doctor.py input.csv --out cleaned.csv --report report.md
```

Compare against a fresh export of the same products (recommended before any overwrite import):

```
python csv_doctor.py edited.csv --baseline export-backup.csv --out cleaned.csv --report report.md
```

Large file, split into importable parts without separating a product's rows:

```
python csv_doctor.py big.csv --out cleaned.csv --report report.md --split
```

| Option | What it does |
| :--- | :--- |
| `input` | The product CSV to check (never modified). |
| `--out FILE` | Write the cleaned CSV: UTF-8, LF line endings, original column order, minimal quoting. |
| `--report FILE` | Write the row-by-row Markdown report. |
| `--json FILE` | Also write findings as JSON. |
| `--baseline FILE` | A fresh Shopify export of the same products. Enables the variant ID risk check. |
| `--strict` | Exit 1 on warnings too. |
| `--bom` | Write a UTF-8 BOM (default: no BOM). |
| `--split` | Write `cleaned.part01.csv`, `cleaned.part02.csv`, ... when the output is larger than the part size. |
| `--split-max-bytes N` | Part size for `--split` (default 14,000,000 bytes, leaving room under the 15 MB limit). |

Exit codes: `0` no errors (and, with `--strict`, no warnings); `1` errors, or a `--baseline` variant ID risk, or warnings with `--strict`; `2` the input could not be read or parsed (including an `.xlsx` workbook renamed to `.csv`), or the arguments are invalid. A variant ID risk is listed as a warning in the report, but it fails the run because the damage cannot be undone after import.

The tool refuses (exit 2) when `--out`, any `--split` part, `--report` or `--json` would overwrite the input file or the `--baseline` file, or when two outputs point at the same file. The input and the baseline export stay untouched as your backups. Old `.partNN` files from an earlier run are listed (`OLD_OUTPUT_FILES`), never deleted.

## What it checks

| Area | Check (code in the report) | Severity |
| :--- | :--- | :--- |
| Excel damage | Scientific notation in barcode/SKU/GTIN/MPN columns (`SCI_NOTATION_ID`). Reports how many digits survived; never guesses the rest. | error |
| | Lost leading zeros in barcodes (`LEADING_ZERO_LOST`): 6, 7, 9, 10 or 11 digits where zero-padding to a GTIN length gives a valid GS1 check digit. Shows the candidate but does not apply it. | warning |
| | `.0` appended to an ID (`FLOAT_SUFFIX_ID`), numeric SKUs shorter than their zero-led siblings (`SKU_LEADING_ZERO_SUSPECT`), invalid GTIN check digit or length (`GTIN_CHECK_DIGIT`, `GTIN_LENGTH`) | warning |
| | IDs longer than 15 digits whose tail is all zeros, Excel's 15-digit precision limit (`EXCEL_PRECISION_LOST`); a cell of exactly 32,767 characters, Excel's cell limit (`EXCEL_CELL_LIMIT`) | warning |
| | Sizes turned into dates such as `1-Mar`, `11-Sep`, `12-Oct`, `2026-03-01` in option values and SKUs (`DATE_CONVERTED`) | warning |
| | Uppercase `TRUE`/`FALSE` (`BOOLEAN_CASE`) | info |
| Headers | Template detection: `new` (URL handle, Option1 name, Barcodes, Product category...), `legacy` (Handle, Option1 Name, Variant Barcode, Product Category...), `mixed`, or `unknown`. Markets columns (`Price / [Market]`, `Compare At Price / [Market]`, `Included / [Market]`) count for both templates. | report |
| | Both `Barcode` and `Barcodes` (`HEADER_BARCODE_AND_BARCODES`); two columns for one field such as `Handle` + `URL handle` (`HEADER_DUPLICATE_FIELD`) | error |
| | Mixed templates, unknown columns, case/spacing differences (`HEADER_TEMPLATE_MIXED`, `HEADER_UNKNOWN`, `HEADER_CASE_MISMATCH`) | warning |
| | Missing Title column, or no handle column while some rows have no Title (`REQUIRED_COLUMN_MISSING`) | error |
| | Variant columns without Option1 name/value (`OPTION_COLUMNS_MISSING`) | warning |
| Category | `Category` column (imported as Collection), `Category` + `Product category`, `Category` + `Collection`, a taxonomy path in `Type`, `Product category` values that are neither a breadcrumb nor an ID | warning |
| Products & variants | Duplicate handle + Option1/2/3 combination with all row numbers (`DUPLICATE_VARIANT`) | error |
| | Variant/image row with empty handle, spaces in handle, first row of a product without Title, two titles under one handle | error |
| | Values that differ only by case (`DUPLICATE_VARIANT_CASE`), inconsistent option names inside a product, option value without option name, product rows split apart (`HANDLE_NOT_CONTIGUOUS`) | warning |
| Values | Non-numeric or negative prices (`PRICE_NOT_NUMERIC`, `PRICE_NEGATIVE`), non-integer inventory, invalid inventory policy | error |
| | Negative inventory, blank price, tracked variant with blank quantity, unknown tracker/weight unit/status/boolean, image URL without http(s), more than 20 barcodes in a cell (escaped `\;` inside a barcode is respected) | warning |
| | Image-only rows (`IMAGE_ROW`) | info |
| Encoding | Not UTF-8: decoded as cp1252 with a warning and every re-encoded cell listed (`ENCODING_FALLBACK`); UTF-16 input with or without a byte order mark; mojibake such as `CafÃ©` with the likely original shown (`MOJIBAKE`); replacement characters; curly quotes wrapping a cell; semicolon/tab separated files | warning / error |
| | An `.xlsx`/`.xls` workbook or other binary file saved with a `.csv` name | exit 2 |
| Size | Output larger than 15,000,000 bytes (`FILE_TOO_LARGE`); with `--split`, refuses to split when a product's rows are not together | error |
| Baseline | Same SKU with different option values, baseline variant missing, option name changed, option columns removed: printed as a **VARIANT ID RISK** banner in the console and at the top of the report | warning, exit 1 |
| | A SKU that moved to a different option combination that still exists, for example after sorting one column (`BASELINE_SKU_MOVED`) | warning |

Report and console safety: CSV values are untrusted text. In the Markdown report they appear inside code spans whose fence is longer than any backtick run in the value, and in plain-text cells `<`, `>`, `[`, `]`, backticks and backslashes are escaped, so a cell cannot inject HTML or links into a rendered report. Control characters and invisible direction marks are shown as `\uXXXX` in the report and console. The report contains file names and a short SHA-256, not full paths.

### Safe fixes (the only changes ever made)

1. Trim leading/trailing whitespace in cells and header names.
2. Normalize line endings to LF (inside cells too).
3. Write UTF-8 (re-encoding a cp1252 file).
4. Strip the UTF-8 BOM (add one back with `--bom`).
5. Remove rows where every cell is empty.

Each change appears in the report with row, column, before and after. After writing, the tool re-reads the output and confirms it matches the cleaned cells exactly ("Integrity check: passed"). A test also rebuilds the output from the original file plus the listed changes and requires an exact match, so nothing changes without being listed. Quoting is rewritten in minimal CSV style; cell values are not affected by that. So a file that already uses minimal quoting and LF comes back byte for byte; a file quoted differently comes back cell for cell, with the quoting rewritten.

## How it was tested

Run from this folder:

```
python -m unittest discover -s tests -v
```

Result on Windows 11, Python 3.13.17, 13 Dec 2026 (last lines of the output; the time varies between runs, mostly from the 15 MB file test and the CLI tests that start a new Python process):

```
Ran 91 tests in 13.451s

OK
```

91 tests, 0 failures, 0 errors. They cover:

- Every check above against the synthetic samples, including exact row numbers.
- Clean files (new and legacy template) round-trip byte for byte: output identical to input.
- No digits invented: damaged barcodes and SKUs stay exactly as they were.
- Every applied change is listed (output = original + listed changes).
- cp1252 and UTF-16 input, BOM in and out.
- Baseline comparison: option value change, missing variant, option name change, removed option columns, legacy-vs-new template baseline with no false alarm, CLI banner and exit code.
- Size limit: a file over 15 MB is generated at runtime in a temp folder (nothing large is committed), checked for `FILE_TOO_LARGE`, then split; each part is checked to be under the part size, start with a product's first row, keep every product in one file, and add up to the original rows.
- CLI exit codes 0, 1 and 2 (clean, errors, `--strict`, missing file, bad arguments, broken quoting, empty file, refusing to overwrite the input).
- The committed samples match the generator, and the committed example outputs match the current code.
- Regressions from an adversarial review (`TestReviewRegressions`), each written to fail on the earlier code: `--report`, `--json`, `--out` or a `--split` part can no longer overwrite the input or the baseline backup (also case-insensitively on Windows); outputs must be different files; Markets columns don't make a fresh export look "mixed"; escaped `\;` in Barcodes; non-Latin letters in handles; Excel 15-digit and 32,767-character limits; `.xlsx` renamed to `.csv`, UTF-16 without BOM, NUL bytes; SKUs swapped between variants against a baseline; backticks, HTML and links in CSV values can't break out of the Markdown report; terminal escape codes don't reach the console; split without a handle column; old part files reported.

## Samples and example outputs

`samples/` holds synthetic files made by `tools/make_samples.py` (deterministic). `examples/` holds the cleaned file, report and console transcript for each, made by `tools/build_examples.py`.

| Sample | Shows | Example report |
| :--- | :--- | :--- |
| `clean_products.csv` | Valid file in the current template; round-trips unchanged | `examples/clean_products.report.md` |
| `clean_products_legacy.csv` | Same products with older header names | `examples/clean_products_legacy.report.md` |
| `practice_import_3_products.csv` | Three draft products without image URLs, for a test import on a dev store | *(dev store dry-run sample)* |
| `excel_damaged.csv` | `8.90123E+11`, lost zeros, `11-Sep` / `1-Mar` sizes, `.0` SKU, bad check digit | `examples/excel_damaged.report.md` |
| `duplicate_variants.csv` | Duplicate variants, case-only duplicates, empty handle, handle with spaces, split product rows | `examples/duplicate_variants.report.md` |
| `mixed_headers.csv` | Old + new headers, Barcode + Barcodes, Handle + URL Handle, Category column, taxonomy in Type | `examples/mixed_headers.report.md` |
| `cp1252_products.csv` | Windows-1252 file re-encoded to UTF-8 with every cell listed | `examples/cp1252_products.report.md` |
| `messy_formatting.csv` | BOM, CRLF, trailing spaces, empty rows, `$19.99`, `19,99`, `-3` stock, mojibake, bad image URL | `examples/messy_formatting.report.md` |
| `baseline_export.csv` + `changed_for_reimport.csv` | Renamed option values and a dropped variant: the VARIANT ID RISK banner | `examples/changed_for_reimport.report.md`, `examples/changed_for_reimport.console.txt` |
| (split demo) | `clean_products.csv` with `--split --split-max-bytes 1500` | `examples/split/` |

Barcodes in the samples are computed with the GS1 check digit, mostly in the 200 prefix range. They are made up and must not be used on real products.

## Shopify facts the checks rely on

From the Shopify Help Center, read on 13 Dec 2026:

- [Using CSV files to import and export products](https://help.shopify.com/en/manual/products/import-export/using-csv): current column names; older names stay accepted; a file can't contain both `Barcode` and `Barcodes`; a column named `Category` is imported as the Collection column; `Product category` takes a Standard Product Taxonomy breadcrumb or ID; prices without currency symbol; save as UTF-8 with LF line endings; handles use letters, numbers and dashes, no spaces; up to 20 barcodes separated by semicolons, with `\;` and `\:` as escapes; product CSV quantity applies only to single-location stores; Title is the only required column for new products, URL handle is also required when adding variants, and updates need URL handle and Title; without the Option1 name and Option1 value columns a new default variant is created and existing variants are deleted; Markets exports use `Included / [Market]`, `Price / [Market]` and `Compare At Price / [Market]`.
- [Importing products](https://help.shopify.com/en/manual/products/import-export/import-products): a product CSV can't exceed 15 MB; an import can't be cancelled once it starts; with "Overwrite products with matching handles", blank cells overwrite existing values, and changing Option1/2/3 value data deletes existing variant IDs and creates new ones, which can break third-party dependencies; export a backup first and test a small subset on a dev store.
- [Troubleshooting product CSV imports](https://help.shopify.com/en/manual/products/import-export/common-import-issues): the error messages quoted in the report ("options are not unique", "did not contain product data", "Inventory policy is not included in the list", "Not a valid product category", illegal quoting, UTF-8) and the older 26-column header line used for legacy detection.
- [Exporting products](https://help.shopify.com/en/manual/products/import-export/export-products): sorting a product CSV in a spreadsheet can separate variants and image URLs from their product.

Marked `[unverified]` in the output, because the docs do not say:

- Whether Shopify matches header names case-insensitively.
- Which column wins when two columns map to one field (`Handle` + `URL handle`, `Category` + `Collection`).
- Whether option values that differ only by case count as duplicates.
- What an overwrite import does with existing variants whose rows are left out of the file.
- Whether renaming only an option name (not its values) changes variant IDs.
- Which apps, feeds or links break when variant IDs change (examples come from project notes, not Shopify).
- Whether uppercase `TRUE`/`FALSE` is rejected.
- How an overwrite import matches rows to existing variants, so what exactly happens when a SKU moves to another option combination (`BASELINE_SKU_MOVED`).
- Whether a 32,767-character cell was really cut off by Excel (`EXCEL_CELL_LIMIT`).

## Limitations

- **Not yet run against a real store export.** All files are synthetic, modelled on Shopify's documentation. The Shopify behaviour described above comes from the Help Center, not from a live import made by this project.
- Lost digits cannot be restored. For scientific notation and dropped zeros the only fix is a fresh export or the supplier's original file.
- The date and lost-zero checks are heuristics. A real date option or an internal 11-digit code can trigger a warning; the report says so.
- The Excel checks rely on Microsoft's published limits (15 significant digits per number, 32,767 characters per cell). Excel itself was not run in this project, and an ID that really ends in zeros will also be flagged.
- `Product category` values are checked for format only, not against the taxonomy list.
- Image URLs are not fetched; metafield values and Markets columns are only checked for number/boolean format.
- Without `--baseline` the tool cannot know what is already in the store.
- Shopify does not define "15 MB"; the tool uses the lower reading, 15,000,000 bytes.
- Row numbers count CSV records (header = row 1), which matches spreadsheet rows. Removed empty rows shift the numbering in the cleaned file; the report always uses input row numbers.
- Inventory for multi-location stores belongs in Shopify's separate inventory CSV, which this tool does not check.
- The report is Markdown. Values are escaped for Markdown renderers (GitHub, VS Code preview); it is not an HTML page and is not meant to be served as one.

## Project layout

```
csv_doctor.py              the tool (single file, stdlib only)
tests/test_csv_doctor.py   91 unittest tests
samples/                   synthetic input files
examples/                  cleaned outputs, reports and console transcripts
tools/make_samples.py      regenerates samples/
tools/build_examples.py    regenerates examples/
```
