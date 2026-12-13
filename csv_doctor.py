#!/usr/bin/env python3
"""Shopify Bulk Product & Variant CSV Doctor (Anti-Excel Corruption).

Spec project: built and tested locally on synthetic data. Python 3.13 standard
library only.

It reads a Shopify product CSV, finds spreadsheet damage and import problems,
applies only safe formatting fixes, and writes a row-by-row Markdown report.
Anything that would change product data is reported, never applied.

Usage:
    python csv_doctor.py input.csv --out cleaned.csv --report report.md
        [--baseline original_export.csv] [--strict] [--bom]
        [--split] [--split-max-bytes N] [--json result.json]

Exit codes:
    0  no errors and no variant ID risk (and, with --strict, no warnings)
    1  errors found, a --baseline variant ID risk found, or warnings with --strict
    2  the input could not be read or parsed, or the arguments are invalid (including an
       output path that would overwrite the input, the baseline, or another output)
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

__version__ = "1.1.0"
DOCS_CHECKED = "2026-12-13"

SRC_USING_CSV = "https://help.shopify.com/en/manual/products/import-export/using-csv"
SRC_IMPORT = "https://help.shopify.com/en/manual/products/import-export/import-products"
SRC_ISSUES = "https://help.shopify.com/en/manual/products/import-export/common-import-issues"
SRC_EXPORT = "https://help.shopify.com/en/manual/products/import-export/export-products"

# Shopify's "Importing products" page says a product CSV can't exceed 15 MB.
# It does not say whether 1 MB means 1,000,000 or 1,048,576 bytes, so the tool
# uses the lower reading. Parts written by --split default to 14,000,000 bytes.
SHOPIFY_MAX_BYTES = 15_000_000
DEFAULT_SPLIT_MAX_BYTES = 14_000_000

ERROR, WARNING, INFO = "error", "warning", "info"
SEVERITY_RANK = {ERROR: 0, WARNING: 1, INFO: 2}
EXIT_OK, EXIT_ISSUES, EXIT_FATAL = 0, 1, 2

csv.field_size_limit(2**31 - 1)

# ---------------------------------------------------------------------------
# Header knowledge
# ---------------------------------------------------------------------------


def _option_headers(legacy: bool) -> dict[str, str]:
    out: dict[str, str] = {}
    for n in (1, 2, 3):
        if legacy:
            out[f"Option{n} Name"] = f"option{n}_name"
            out[f"Option{n} Value"] = f"option{n}_value"
            out[f"Option{n} Linked To"] = f"option{n}_linked"
        else:
            out[f"Option{n} name"] = f"option{n}_name"
            out[f"Option{n} value"] = f"option{n}_value"
            out[f"Option{n} LinkedTo"] = f"option{n}_linked"
    return out


# Older column names. The first 26 are the header line printed on Shopify's
# "Troubleshooting product CSV imports" page; the rest appear in older exports.
LEGACY_HEADERS: dict[str, str] = {
    "Handle": "handle",
    "Body (HTML)": "body",
    "Product Category": "product_category",
    "Published": "published",
    "Variant SKU": "sku",
    "Variant Grams": "grams",
    "Variant Inventory Tracker": "inventory_tracker",
    "Variant Inventory Qty": "inventory_qty",
    "Variant Inventory Policy": "inventory_policy",
    "Variant Fulfillment Service": "fulfillment_service",
    "Variant Price": "price",
    "Variant Compare-at Price": "compare_at_price",
    "Variant Compare At Price": "compare_at_price",
    "Variant Requires Shipping": "requires_shipping",
    "Variant Taxable": "taxable",
    "Variant Barcode": "barcode",
    "Image Src": "image_src",
    "Image Position": "image_position",
    "Image Alt Text": "image_alt",
    "Gift Card": "gift_card",
    "SEO Title": "seo_title",
    "SEO Description": "seo_description",
    "Variant Image": "variant_image",
    "Variant Weight Unit": "weight_unit",
    "Variant Tax Code": "tax_code",
    **_option_headers(legacy=True),
}

# Current column names from Shopify's "Using CSV files to import and export
# products" page (checked 2026-12-13). "Barcode" is the earlier singular name of
# "Barcodes"; a file containing both fails to import.
NEW_HEADERS: dict[str, str] = {
    "URL handle": "handle",
    "Description": "body",
    "Product category": "product_category",
    "Published on online store": "published",
    "Collection": "collection",
    "SKU": "sku",
    "Barcode": "barcode",
    "Barcodes": "barcode",
    "Price": "price",
    "Compare-at price": "compare_at_price",
    "Charge tax": "taxable",
    "Inventory tracker": "inventory_tracker",
    "Inventory quantity": "inventory_qty",
    "Continue selling when out of stock": "inventory_policy",
    "Weight value (grams)": "grams",
    "Weight unit for display": "weight_unit",
    "Packed product length": "packed_length",
    "Packed product width": "packed_width",
    "Packed product height": "packed_height",
    "Packed product dimension unit": "packed_unit",
    "Requires shipping": "requires_shipping",
    "Fulfillment service": "fulfillment_service",
    "Product image URL": "image_src",
    "Image position": "image_position",
    "Image alt text": "image_alt",
    "Variant image URL": "variant_image",
    "Gift card": "gift_card",
    "SEO title": "seo_title",
    "SEO description": "seo_description",
    **_option_headers(legacy=False),
}

SHARED_HEADERS: dict[str, str] = {
    "Title": "title",
    "Vendor": "vendor",
    "Type": "type",
    "Tags": "tags",
    "Status": "status",
    "Cost per item": "cost",
    "Google Shopping / Google Product Category": "google_product_category",
}

# (prefix, template, key family)
# The using-csv page lists "Compare-at price / International" in its column table, but its Markets section says
# current exports name market columns "Included / [Market]", "Price / [Market]" and "Compare At Price / [Market]".
# Both spellings therefore count as "shared", so a fresh export from a store with Markets is not reported as mixed.
PREFIX_RULES: list[tuple[str, str, str]] = [
    ("Google Shopping / ", "shared", "google_shopping"),
    ("Price / ", "shared", "market_price"),
    ("Compare-at price / ", "shared", "market_compare_at"),
    ("Compare At Price / ", "shared", "market_compare_at"),
    ("Included / ", "shared", "market_included"),
]
METAFIELD_RE = re.compile(r"\((product|variant)\.metafields\.[^)]+\)\s*$")

ALL_EXACT: dict[str, tuple[str, str]] = {}
for _name, _key in SHARED_HEADERS.items():
    ALL_EXACT[_name] = (_key, "shared")
for _name, _key in LEGACY_HEADERS.items():
    ALL_EXACT[_name] = (_key, "legacy")
for _name, _key in NEW_HEADERS.items():
    ALL_EXACT[_name] = (_key, "new")
ALL_EXACT["Category"] = ("category_column", "special")

VARIANT_KEYS = {
    "sku", "barcode", "price", "compare_at_price", "cost", "grams",
    "inventory_tracker", "inventory_qty", "inventory_policy",
    "fulfillment_service", "requires_shipping", "taxable", "variant_image",
    "weight_unit", "tax_code", "option1_value", "option2_value",
    "option3_value", "packed_length", "packed_width", "packed_height",
    "packed_unit",
}
VARIANT_FAMILIES = {"market_price", "market_compare_at"}
IMAGE_KEYS = {"image_src", "image_position", "image_alt"}
PRICE_KEYS = {"price", "compare_at_price", "cost"}
PRICE_FAMILIES = {"market_price", "market_compare_at"}
BOOL_KEYS = {"published", "gift_card", "requires_shipping", "taxable"}
BOOL_FAMILIES = {"market_included"}

GTIN_HEADER_RE = re.compile(r"barcode|gtin|upc|\bean\b|isbn", re.I)
ID_HEADER_RE = re.compile(r"barcode|gtin|upc|\bean\b|isbn|\bmpn\b|\bsku\b", re.I)

# ---------------------------------------------------------------------------
# Value patterns
# ---------------------------------------------------------------------------

# Spreadsheets write scientific notation with a signed exponent (8.90123E+11), so a SKU such as
# "12E4" is not treated as damage.
SCI_RE = re.compile(r"^([+-]?)(\d+)(?:[.,](\d+))?[eE]([+-]\d+)$")
FLOAT_SUFFIX_RE = re.compile(r"^\d+\.0+$")
DIGITS_RE = re.compile(r"^\d+$")
PRICE_RE = re.compile(r"^(\d+(\.\d+)?|\.\d+)$")
INT_RE = re.compile(r"^-?\d+$")
# Control characters and invisible direction/zero-width marks. They are shown as \uXXXX in the report and console
# so a cell cannot inject terminal escape codes or visually reorder text.
CONTROL_RE = re.compile("[\u0000-\u001f\u007f-\u009f​-‏‪-‮⁦-⁩﻿]")
MD_SPECIAL_RE = re.compile(r"([\\`<>\[\]|])")
EXCEL_MAX_CELL_CHARS = 32_767   # Excel's maximum characters per cell
EXCEL_MAX_DIGITS = 15           # Excel keeps 15 significant digits of a number
TAXONOMY_ID_RE = re.compile(r"^[a-z]{2}(-\d+)*$")
BARCODE_PREFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*:\s*")
_MONTHS = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)"
DATE_PATTERNS = [
    re.compile(rf"^\d{{1,2}}-{_MONTHS}$", re.I),            # 1-Mar  (from 3/1 or 1-3)
    re.compile(rf"^{_MONTHS}-\d{{1,4}}$", re.I),            # Oct-12 (from 10-12)
    re.compile(rf"^\d{{1,2}}-{_MONTHS}-\d{{2,4}}$", re.I),  # 1-Mar-26
    re.compile(r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2})?)?$"),
    re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}$"),
]
MOJIBAKE_HINT_RE = re.compile("[\u00c2\u00c3\u00c5\u00e2][\u0080-\u00bf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc\u2013\u2014\u2018\u2019\u201a\u201c\u201d\u201e\u2020\u2021\u2022\u2026\u2030\u2039\u203a\u20ac\u2122]")

GTIN_LENGTHS = (8, 12, 13, 14)
STATUS_VALUES = {"active", "draft", "archived"}
POLICY_VALUES = {"deny", "continue"}
TRACKER_VALUES = {"shopify", "shipwire", "amazon_marketplace_web"}
WEIGHT_UNITS = {"g", "kg", "lb", "oz"}
FULFILLMENT_RE = re.compile(r"^[a-z0-9_]+(-[a-z0-9_]+)*$")

# One line per check: (title, plain-language meaning)
CHECKS: dict[str, tuple[str, str]] = {
    "FATAL_PARSE": ("CSV could not be parsed", "Broken quoting or a damaged file. Shopify reports this kind of problem as 'Illegal quoting' or 'Missing or stray quote'."),
    "ENCODING_FALLBACK": ("Not UTF-8", "Shopify needs UTF-8. The file was decoded with a Windows code page; check the re-encoded cells."),
    "ENCODING_UTF16": ("UTF-16 file", "Saved as Unicode text by a spreadsheet. Re-encoded to UTF-8."),
    "DELIMITER_NOT_COMMA": ("Not comma separated", "The header looks semicolon or tab separated. Shopify needs commas."),
    "MOJIBAKE": ("Garbled characters", "Text that was UTF-8 was read as Windows-1252 and saved again (for example 'CafÃ©')."),
    "REPLACEMENT_CHAR": ("Lost characters", "The cell contains the replacement character; the original character is already gone."),
    "SMART_QUOTES": ("Curly quotes around a cell", "Spreadsheets can add curly quotes, which Shopify lists as a cause of quoting errors."),
    "HEADER_EMPTY": ("Empty header cell", "A column has no name."),
    "HEADER_DUPLICATE_FIELD": ("Same field twice", "Two columns map to the same Shopify field. Keep one."),
    "HEADER_BARCODE_AND_BARCODES": ("Barcode and Barcodes both present", "Shopify says a file with both columns fails to import."),
    "HEADER_TEMPLATE_MIXED": ("Old and new header names mixed", "Shopify accepts old names, but mixing both styles in one file makes mistakes likely."),
    "HEADER_CASE_MISMATCH": ("Header spelled differently", "Not an exact Shopify column name (case or spacing differs)."),
    "HEADER_UNKNOWN": ("Unknown column", "Not a Shopify product CSV column this tool knows."),
    "REQUIRED_COLUMN_MISSING": ("Required column missing", "Title is always required; the handle column is required for updates and for multi-row products."),
    "OPTION_COLUMNS_MISSING": ("No Option1 columns", "Shopify's docs say that without Option1 name/value a new default variant is created and existing variants are deleted."),
    "CATEGORY_AS_COLLECTION": ("'Category' column", "Shopify imports a column named Category as the Collection column, not as the taxonomy category."),
    "CATEGORY_AND_PRODUCT_CATEGORY": ("Category and Product category both present", "Two different things: Category becomes a collection, Product category is the taxonomy."),
    "CATEGORY_AND_COLLECTION": ("Category and Collection both present", "Both feed the Collection field."),
    "TYPE_LOOKS_LIKE_TAXONOMY": ("Type holds a taxonomy path", "Type is a free label; the Standard Product Taxonomy value belongs in Product category."),
    "PRODUCT_CATEGORY_FORMAT": ("Product category format", "Shopify needs the full taxonomy breadcrumb or the category ID."),
    "NO_DATA_ROWS": ("No product rows", "Only a header line was found."),
    "RAGGED_ROW": ("Wrong number of cells", "The row has more or fewer cells than the header; usually a quoting problem."),
    "EMPTY_HANDLE": ("Empty handle", "A variant or image row with no handle cannot be attached to a product."),
    "MISSING_HANDLE_HAS_TITLE": ("Product without handle", "Fine for a brand-new single-row product; updates and extra rows need the handle."),
    "HANDLE_HAS_SPACES": ("Spaces in handle", "Shopify handles can't contain spaces."),
    "HANDLE_UNUSUAL_CHARS": ("Unusual handle characters", "Shopify documents letters, numbers and dashes only."),
    "HANDLE_ONLY_ROW": ("Row with only a handle", "The row has a handle and nothing else."),
    "FIRST_ROW_NO_TITLE": ("First row of a product has no Title", "Shopify ignores such lines ('did not contain product data')."),
    "HANDLE_TITLE_CONFLICT": ("Two titles for one handle", "Two products appear to share one handle."),
    "HANDLE_NOT_CONTIGUOUS": ("Product rows not together", "Rows for one handle are split by other products, typical after sorting in a spreadsheet."),
    "DUPLICATE_VARIANT": ("Duplicate variant", "Same handle and same Option1/2/3 values. Shopify rejects this ('options are not unique')."),
    "DUPLICATE_VARIANT_CASE": ("Variants differ only by case", "Option values differ only in upper/lower case or spacing."),
    "OPTION_NAME_INCONSISTENT": ("Option name differs inside a product", "Rows of the same product use different option names."),
    "OPTION_VALUE_WITHOUT_NAME": ("Option value without option name", "The product has OptionN values but no OptionN name."),
    "OPTION_VALUE_MISSING": ("Variant row without option value", "Other variants of the product have option values; this one does not."),
    "OPTION_GAP": ("Option2/3 without Option1", "A later option is filled while an earlier one is empty."),
    "SCI_NOTATION_ID": ("Scientific notation in an ID column", "A spreadsheet turned a barcode/SKU into a number like 8.90123E+11. Lost digits cannot be recovered from this file."),
    "SCI_NOTATION_OTHER": ("Scientific notation", "A value looks like a spreadsheet number conversion."),
    "FLOAT_SUFFIX_ID": ("'.0' added to an ID", "A spreadsheet stored the ID as a decimal number."),
    "EXCEL_PRECISION_LOST": ("Digits after the 15th replaced by zeros", "Excel keeps 15 significant digits; longer numeric IDs end in zeros after a save."),
    "EXCEL_CELL_LIMIT": ("Cell exactly 32,767 characters", "Excel's maximum cell length; long text may have been cut off."),
    "LEADING_ZERO_LOST": ("Leading zero probably lost", "The barcode is one or more digits short of a GTIN length; padding with zeros gives a valid check digit."),
    "GTIN_LENGTH": ("Unusual barcode length", "Numeric barcode is not 8, 12, 13 or 14 digits."),
    "GTIN_CHECK_DIGIT": ("Barcode check digit invalid", "Numeric barcode of GTIN length whose check digit does not match."),
    "BARCODES_TOO_MANY": ("More than 20 barcodes", "Shopify allows up to 20 barcodes per variant."),
    "SKU_LEADING_ZERO_SUSPECT": ("SKU may have lost leading zeros", "Shorter than the other numeric SKUs, which start with 0."),
    "DATE_CONVERTED": ("Looks like a date", "Spreadsheets turn sizes like 3/1 or 10-12 into dates such as 1-Mar or 12-Oct."),
    "PRICE_NOT_NUMERIC": ("Price is not a plain number", "Shopify wants the amount only, no currency symbol or thousands separator."),
    "PRICE_NEGATIVE": ("Negative price", "Prices can't be negative."),
    "PRICE_BLANK": ("Blank price on a variant row", "Shopify's docs say a blank price defaults to 0.00."),
    "INVENTORY_NOT_INTEGER": ("Inventory is not a whole number", "Shopify reports 'Inventory quantity is not a number'."),
    "INVENTORY_NEGATIVE": ("Negative inventory", "Allowed by Shopify (overselling), but usually a data mistake."),
    "INVENTORY_BLANK_TRACKED": ("Tracked variant with blank quantity", "Shopify can report 'Inventory quantity can't be blank' when the tracker is shopify."),
    "INVENTORY_POLICY_INVALID": ("Invalid inventory policy", "Must be deny or continue."),
    "INVENTORY_TRACKER_INVALID": ("Unknown inventory tracker", "Documented values: shopify, shipwire, amazon_marketplace_web, or blank."),
    "FULFILLMENT_INVALID": ("Fulfillment service format", "Documented: manual, shipwire, webgistix, amazon_marketplace_web or a lowercase-dashed custom name."),
    "WEIGHT_UNIT_INVALID": ("Unknown weight unit", "Documented values: g, kg, lb, oz."),
    "GRAMS_NOT_NUMERIC": ("Weight is not a number", "Weight value (grams) should be numeric."),
    "BOOLEAN_INVALID": ("Not true/false", "This column takes true or false."),
    "BOOLEAN_CASE": ("Uppercase TRUE/FALSE", "Typical Excel conversion; Shopify documents lowercase true/false."),
    "STATUS_INVALID": ("Unknown status", "Documented values: active, draft, archived."),
    "STATUS_BLANK": ("Status blank on product row", "Shopify says the Status column needs a value when present."),
    "IMAGE_ROW": ("Image rows", "Rows that only add extra product images."),
    "IMAGE_URL_INVALID": ("Image URL not http(s)", "Shopify downloads images from public URLs."),
    "IMAGE_POSITION_INVALID": ("Image position not a positive whole number", "Image position is a display order starting at 1."),
    "FILE_TOO_LARGE": ("File over 15 MB", "Shopify says a product CSV can't exceed 15 MB. Use --split."),
    "SPLIT_WRITTEN": ("File split", "The cleaned file was written in parts without splitting any product."),
    "SPLIT_NOT_NEEDED": ("Split not needed", "The file is under the part size; one file was written."),
    "SPLIT_NOT_CONTIGUOUS": ("Cannot split safely", "Some products' rows are not together, so a split could separate them."),
    "SPLIT_GROUP_TOO_LARGE": ("One product larger than a part", "A single product's rows exceed the part size."),
    "BASELINE_OPTION_VALUES_CHANGED": ("Option values changed (variant ID risk)", "Same SKU, different Option values compared with the baseline export."),
    "BASELINE_VARIANT_MISSING": ("Variant missing (variant ID risk)", "A variant in the baseline export is not in the new file with the same option values."),
    "BASELINE_OPTION_NAME_CHANGED": ("Option name changed (variant ID risk)", "OptionN name differs from the baseline export."),
    "BASELINE_OPTION_COLUMNS_REMOVED": ("Option columns removed (variant ID risk)", "The baseline has options but the new file has no Option1 columns."),
    "BASELINE_SKU_MOVED": ("SKU moved to another variant", "Both option combinations still exist, but a SKU now sits on a different one than in the baseline."),
    "BASELINE_NEW_VARIANT": ("New variant", "Not in the baseline; Shopify will create it."),
    "BASELINE_NEW_PRODUCT": ("New product", "Handle not in the baseline export."),
    "BASELINE_PRODUCT_NOT_IN_FILE": ("Product not in new file", "Handle is in the baseline but not in this file."),
    "BASELINE_NO_HANDLE": ("Baseline has no handle column", "Cannot compare variants without handles."),
    "BASELINE_UNREADABLE": ("Baseline could not be read", "The baseline export is empty or not valid CSV."),
    "INTEGRITY_FAILED": ("Written file does not match", "Re-reading the output did not give the expected cells."),
    "OUTPUT_COLLISION": ("Output would overwrite a source file", "An output path points at the input or baseline file. Nothing was written."),
    "OLD_OUTPUT_FILES": ("Old output files in the folder", "Files that look like output of an earlier run were not rewritten by this run."),
}

LOUD_CODES = {
    "BASELINE_OPTION_VALUES_CHANGED",
    "BASELINE_VARIANT_MISSING",
    "BASELINE_OPTION_NAME_CHANGED",
    "BASELINE_OPTION_COLUMNS_REMOVED",
}

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class Issue:
    severity: str
    code: str
    message: str
    row: int | None = None
    column: str | None = None
    value: str | None = None


@dataclass
class Change:
    code: str
    description: str
    row: int | None = None
    column: str | None = None
    before: str | None = None
    after: str | None = None


@dataclass
class Column:
    index: int
    name: str
    key: str | None
    template: str
    exact: bool = True
    matched_as: str | None = None


@dataclass
class Row:
    num: int
    cells: list[str]


@dataclass
class Result:
    input_name: str
    input_bytes: int = 0
    input_sha256: str = ""
    encoding: str = ""
    had_bom: bool = False
    template: str = "unknown"
    header: list[str] = field(default_factory=list)
    columns: list[Column] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    outputs: list[dict] = field(default_factory=list)
    baseline_name: str | None = None
    fatal: str | None = None
    integrity: str | None = None
    serialized_bytes: int = 0
    exit_code: int = EXIT_OK

    def add(self, severity: str, code: str, message: str, row: int | None = None,
            column: str | None = None, value: str | None = None) -> None:
        self.issues.append(Issue(severity, code, message, row, column, value))

    def count(self, severity: str) -> int:
        return sum(1 for i in self.issues if i.severity == severity)

    def codes(self, severity: str | None = None) -> set[str]:
        return {i.code for i in self.issues if severity is None or i.severity == severity}


class FatalInputError(Exception):
    """The input cannot be read or parsed as CSV."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def gtin_check_digit(body: str) -> int:
    """GS1 mod-10 check digit for the digits *before* the check digit."""
    total = 0
    for i, ch in enumerate(reversed(body)):
        total += int(ch) * (3 if i % 2 == 0 else 1)
    return (10 - total % 10) % 10


def gtin_is_valid(digits: str) -> bool:
    if not DIGITS_RE.match(digits) or len(digits) < 2:
        return False
    return gtin_check_digit(digits[:-1]) == int(digits[-1])


def describe_sci(value: str) -> str:
    """Explain how many digits survived a spreadsheet's scientific notation."""
    m = SCI_RE.match(value)
    if not m:
        return ""
    int_part, frac, exp = m.group(2), m.group(3) or "", int(m.group(4))
    significant = (int_part + frac).lstrip("0")
    if exp < 0:
        return "The value is not even a whole number any more."
    int_digits = len(int_part.lstrip("0") or "0") + exp
    kept = len(significant)
    if kept < int_digits:
        return (f"The number had at least {int_digits} digits but only {kept} survive; "
                f"{int_digits - kept} digit(s) are gone and any leading zero is gone too.")
    return ("All significant digits may still be there, but any leading zero is gone "
            "and the cell is now a number, not text.")


def looks_like_date(value: str) -> bool:
    return any(p.match(value) for p in DATE_PATTERNS)


def repair_mojibake(value: str) -> str | None:
    if not MOJIBAKE_HINT_RE.search(value):
        return None
    try:
        fixed = value.encode("cp1252").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return ""
    return fixed if fixed != value else None


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def visible(text: str) -> str:
    """Show control and invisible direction characters as \\uXXXX (report and console output only)."""
    return CONTROL_RE.sub(lambda m: f"\\u{ord(m.group()):04x}", text)


def split_barcodes(value: str) -> list[str]:
    """Split a Barcodes cell on semicolons, honouring Shopify's escapes (\\; \\: \\\\)."""
    tokens: list[str] = []
    cur: list[str] = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            cur.append(value[i:i + 2])
            i += 2
            continue
        if ch == ";":
            tokens.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    tokens.append("".join(cur))
    return [t.strip() for t in tokens if t.strip()]


def handle_chars_ok(handle: str) -> bool:
    """Shopify documents letters, numbers and dashes. Letters include non-Latin letters."""
    return all(ch.isalnum() or ch == "-" for ch in handle)


def same_path(a: Path, b: Path) -> bool:
    """True when two paths name the same file (case-insensitive on Windows, follows links)."""
    try:
        if a.exists() and b.exists():
            return os.path.samefile(a, b)
    except OSError:
        pass
    return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def part_pattern(out: Path) -> re.Pattern:
    return re.compile(rf"{re.escape(out.stem)}\.part\d{{2,}}{re.escape(out.suffix)}", re.I)


def would_be_written(out: Path, path: Path, split: bool) -> bool:
    """Could a run with --out `out` (and maybe --split) write to `path`?"""
    if same_path(out, path):
        return True
    return split and same_path(out.parent, path.parent) and bool(part_pattern(out).fullmatch(path.name))


def guess_utf16(raw: bytes) -> str | None:
    """Detect UTF-16 without a BOM from the position of NUL bytes (mostly-ASCII text)."""
    if len(raw) < 2 or len(raw) % 2:
        return None
    half = len(raw) // 2
    even_nul = raw[0::2].count(0)
    odd_nul = raw[1::2].count(0)
    if odd_nul > 0.3 * half and even_nul <= 0.05 * odd_nul:
        return "utf-16-le"
    if even_nul > 0.3 * half and odd_nul <= 0.05 * even_nul:
        return "utf-16-be"
    return None


def serialize_rows(header: list[str], rows: list[list[str]]) -> tuple[str, list[str]]:
    """CSV text for the header and each row: minimal quoting, LF line endings."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(header)
    header_text = buf.getvalue()
    texts: list[str] = []
    for cells in rows:
        buf.seek(0)
        buf.truncate(0)
        writer.writerow(cells)
        texts.append(buf.getvalue())
    return header_text, texts


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def decode_bytes(raw: bytes, result: Result) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        result.had_bom = True
        raw = raw[3:]
        result.changes.append(Change(
            "BOM_STRIPPED",
            "Removed the UTF-8 byte order mark (BOM) from the start of the file. Use --bom to write one back.",
            1, None, "BOM (EF BB BF)", "(none)"))
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        result.encoding = "utf-16"
        result.add(WARNING, "ENCODING_UTF16",
                   "The file is UTF-16 (spreadsheet 'Unicode Text' style). It was decoded and written as UTF-8, "
                   "which Shopify requires. Check that the file is comma separated.")
        return raw.decode("utf-16")
    if b"\x00" in raw:
        # Valid UTF-8 CSV text never contains NUL bytes, but UTF-16 text without a BOM decodes as "valid" UTF-8
        # full of NULs, so check this before trying UTF-8.
        enc = guess_utf16(raw)
        if enc is None:
            raise FatalInputError(
                "The file contains NUL bytes, so it is not a plain-text CSV (it may be a binary or spreadsheet file). "
                "Export it again as 'CSV UTF-8'.")
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError as exc:
            raise FatalInputError(f"The file looks like UTF-16 without a byte order mark but could not be decoded: {exc}.") from exc
        result.encoding = f"{enc} (no BOM)"
        result.add(WARNING, "ENCODING_UTF16",
                   f"The file is UTF-16 without a byte order mark (detected as {enc}). It was decoded and written as UTF-8, "
                   "which Shopify requires. Check the cells look right and that the file is comma separated.")
        return text
    try:
        text = raw.decode("utf-8")
        result.encoding = "utf-8 (BOM removed)" if result.had_bom else "utf-8"
        return text
    except UnicodeDecodeError as exc:
        pos = exc.start
        line = raw.count(b"\n", 0, pos) + 1
        try:
            text = raw.decode("cp1252")
            result.encoding = "cp1252 (fallback)"
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
            result.encoding = "latin-1 (fallback)"
        result.add(WARNING, "ENCODING_FALLBACK",
                   f"The file is not valid UTF-8 (first bad byte 0x{raw[pos]:02X} at byte {pos}, physical line {line}). "
                   f"It was decoded as {result.encoding.split()[0]} and written as UTF-8. Every re-encoded cell is listed "
                   "under Changes; if a character looks wrong there, the source used a different code page, so re-save "
                   "the file as 'CSV UTF-8' from the app that created it.")
        return text


def parse_records(text: str) -> list[list[str]]:
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    records: list[list[str]] = []
    try:
        for cells in reader:
            records.append(cells)
    except csv.Error as exc:
        raise FatalInputError(
            f"CSV parse error after record {len(records)} (near physical line {reader.line_num}): {exc}. "
            "This usually means a missing or stray double quote. Shopify reports the same problem as "
            "'Illegal quoting' or 'Missing or stray quote'.") from exc
    return records


def load_records(path: Path, result: Result) -> list[list[str]]:
    raw = path.read_bytes()
    result.input_bytes = len(raw)
    result.input_sha256 = sha256_bytes(raw)
    if not raw.strip(b"\xef\xbb\xbf \r\n\t"):
        raise FatalInputError("The file is empty.")
    if raw.startswith(b"PK\x03\x04"):
        raise FatalInputError(
            "This is a zip file, most likely an Excel workbook (.xlsx) with a .csv name. Shopify imports only CSV text. "
            "Open it in the spreadsheet app and save as 'CSV UTF-8', or export again from Shopify.")
    if raw.startswith(b"\xd0\xcf\x11\xe0"):
        raise FatalInputError(
            "This is an older Excel workbook (.xls), not a CSV. Save it as 'CSV UTF-8' or export again from Shopify.")
    text = decode_bytes(raw, result)
    crlf = text.count("\r\n")
    lone_cr = text.count("\r") - crlf
    if crlf or lone_cr:
        parts = []
        if crlf:
            parts.append(f"{crlf} CRLF")
        if lone_cr:
            parts.append(f"{lone_cr} CR")
        result.changes.append(Change(
            "LINE_ENDINGS",
            f"Converted {' and '.join(parts)} line break(s) to LF, as Shopify asks for LF-style linefeeds. "
            "Line breaks inside cells are also listed per cell below.",
            None, None, " + ".join(parts), "LF"))
    records = parse_records(text)
    if not records or not any(c.strip() for c in records[0]):
        raise FatalInputError("The first line is empty. Shopify expects the column headers on line 1.")
    return records


# ---------------------------------------------------------------------------
# Safe fixes
# ---------------------------------------------------------------------------


def apply_safe_fixes(records: list[list[str]], result: Result) -> tuple[list[str], list[Row]]:
    reencoded = result.encoding.startswith(("cp1252", "latin-1"))
    header_raw = records[0]
    header: list[str] = []
    for ci, name in enumerate(header_raw):
        clean = name.strip()
        if clean != name:
            result.changes.append(Change("HEADER_TRIM", "Trimmed spaces around a header name (Shopify flags extra spaces in the header line).",
                                         1, clean or f"(column {ci + 1})", name, clean))
        if reencoded and any(ord(ch) > 127 for ch in clean):
            result.changes.append(Change("REENCODED", "Header re-encoded to UTF-8 (characters unchanged).", 1, clean, None, clean))
        header.append(clean)

    def col_name(ci: int) -> str:
        if ci < len(header):
            return header[ci] or f"(column {ci + 1})"
        return f"(extra cell {ci + 1})"

    rows: list[Row] = []
    for num, cells in enumerate(records[1:], start=2):
        if not cells or all(not c.strip() for c in cells):
            result.changes.append(Change("EMPTY_ROW_REMOVED", "Removed a row with no data in any cell.",
                                         num, None, ",".join(cells) if cells else "(blank line)", "(removed)"))
            continue
        fixed: list[str] = []
        for ci, value in enumerate(cells):
            v = value
            if "\r" in v:
                nv = v.replace("\r\n", "\n").replace("\r", "\n")
                result.changes.append(Change("CELL_LINE_ENDINGS", "Converted line breaks inside the cell to LF.", num, col_name(ci), v, nv))
                v = nv
            sv = v.strip()
            if sv != v:
                result.changes.append(Change("TRIM_WHITESPACE", "Trimmed leading/trailing whitespace.", num, col_name(ci), v, sv))
                v = sv
            if reencoded and any(ord(ch) > 127 for ch in v):
                result.changes.append(Change("REENCODED", "Re-encoded to UTF-8 (characters shown as decoded; please confirm they look right).",
                                             num, col_name(ci), None, v))
            fixed.append(v)
        rows.append(Row(num, fixed))
    return header, rows


# ---------------------------------------------------------------------------
# Header analysis
# ---------------------------------------------------------------------------


def classify_header(name: str) -> tuple[str | None, str, bool, str | None]:
    """Return (key, template, exact, matched_as)."""
    if name in ALL_EXACT:
        key, tmpl = ALL_EXACT[name]
        return key, tmpl, True, name
    for prefix, tmpl, family in PREFIX_RULES:
        if name.startswith(prefix) and len(name) > len(prefix):
            return f"{family}:{name[len(prefix):]}", tmpl, True, name
    if METAFIELD_RE.search(name):
        return f"metafield:{name}", "shared", True, name
    norm = " ".join(name.split()).lower()
    matches = [n for n in ALL_EXACT if n.lower() == norm]
    if matches:
        templates = {ALL_EXACT[m][1] for m in matches}
        key = ALL_EXACT[matches[0]][0]
        tmpl = templates.pop() if len(templates) == 1 else "shared"
        return key, tmpl, False, " or ".join(sorted(matches))
    for prefix, tmpl, family in PREFIX_RULES:
        if norm.startswith(prefix.lower()) and len(norm) > len(prefix):
            return f"{family}:{name[len(prefix):].strip()}", tmpl, False, prefix + "..."
    return None, "unknown", False, None


def analyze_header(header: list[str], result: Result) -> dict[str, list[int]]:
    fmap: dict[str, list[int]] = {}
    legacy_cols, new_cols = [], []
    for idx, name in enumerate(header):
        if not name:
            result.columns.append(Column(idx, name, None, "unknown", False))
            result.add(WARNING, "HEADER_EMPTY", f"Column {idx + 1} has no header name.", 1, f"(column {idx + 1})")
            continue
        key, tmpl, exact, matched = classify_header(name)
        result.columns.append(Column(idx, name, key, tmpl, exact, matched))
        if key is None:
            result.add(WARNING, "HEADER_UNKNOWN",
                       "Not a Shopify product CSV column this tool knows. Shopify may ignore it or ask you to choose column "
                       "headings during import. Remove it or rename it to the exact Shopify name.", 1, name)
            continue
        if not exact:
            result.add(WARNING, "HEADER_CASE_MISMATCH",
                       f"Not an exact Shopify column name; closest match is '{matched}'. Use the exact spelling "
                       "[unverified whether Shopify matches headers case-insensitively].", 1, name)
        fmap.setdefault(key, []).append(idx)
        if tmpl == "legacy":
            legacy_cols.append(name)
        elif tmpl == "new":
            new_cols.append(name)

    if delimiter_suspect(header):
        result.add(ERROR, "DELIMITER_NOT_COMMA",
                   "The header is one cell that contains semicolons or tabs. The file was probably saved with a regional "
                   "list separator. Shopify needs comma-separated values: re-export with commas.", 1, header[0][:40])

    # Same exact header twice, or two names for the same field
    for key, idxs in fmap.items():
        if len(idxs) < 2:
            continue
        names = [header[i] for i in idxs]
        if key == "barcode" and "Barcode" in names and "Barcodes" in names:
            result.add(ERROR, "HEADER_BARCODE_AND_BARCODES",
                       "The file has both a Barcode and a Barcodes column. Shopify's CSV guide says a file with both fails to "
                       "import. Keep Barcodes (the current name) and move any values across.", 1, ", ".join(names))
            continue
        result.add(ERROR, "HEADER_DUPLICATE_FIELD",
                   f"Columns {', '.join(repr(n) for n in names)} all map to the same Shopify field. Keep one column "
                   "[unverified which one Shopify would use].", 1, ", ".join(names))

    if legacy_cols and new_cols:
        result.template = "mixed"
        result.add(WARNING, "HEADER_TEMPLATE_MIXED",
                   f"Old-style names ({', '.join(legacy_cols[:6])}{'...' if len(legacy_cols) > 6 else ''}) and current names "
                   f"({', '.join(new_cols[:6])}{'...' if len(new_cols) > 6 else ''}) are mixed. Shopify accepts older names, "
                   "but start from one fresh export so every column follows one template.", 1, None)
    elif legacy_cols:
        result.template = "legacy"
    elif new_cols:
        result.template = "new"
    else:
        result.template = "unknown"

    # Required columns
    if "title" not in fmap:
        result.add(ERROR, "REQUIRED_COLUMN_MISSING",
                   "No Title column. Shopify requires Title for new products and for updates.", 1, "Title")
    if "handle" not in fmap:
        result.add(WARNING, "REQUIRED_COLUMN_MISSING",
                   "No handle column (URL handle / Handle). It is required for updates and for any product with more than one "
                   "row (variants or extra images). Without it each row becomes a separate new product.", 1, "URL handle")

    has_variant_cols = any(k in VARIANT_KEYS - {"option1_value", "option2_value", "option3_value"} or
                           k.split(":")[0] in VARIANT_FAMILIES for k in fmap)
    if has_variant_cols and ("option1_name" not in fmap or "option1_value" not in fmap):
        result.add(WARNING, "OPTION_COLUMNS_MISSING",
                   "Variant columns are present but Option1 name / Option1 value are not. Shopify's CSV guide says variant "
                   "columns such as SKU need the Option1 name and Option1 value columns too, and that without them a new "
                   "default variant is created and existing variants are deleted. Fine only for brand-new single-variant "
                   "products; for updates keep the Option columns from your export.", 1, "Option1 name")

    # Category handling
    has_category = "category_column" in fmap
    if has_category:
        result.add(WARNING, "CATEGORY_AS_COLLECTION",
                   "Shopify imports a column named 'Category' as the Collection column. If these values are meant to be "
                   "Shopify's Standard Product Taxonomy, rename the column to 'Product category'.", 1, header[fmap["category_column"][0]])
        if "product_category" in fmap:
            result.add(WARNING, "CATEGORY_AND_PRODUCT_CATEGORY",
                       "Both 'Category' and 'Product category' are present. They are different fields: Category is imported "
                       "as a collection, Product category sets the taxonomy category. Make sure each holds what you intend.",
                       1, f"{header[fmap['category_column'][0]]}, {header[fmap['product_category'][0]]}")
        if "collection" in fmap:
            result.add(WARNING, "CATEGORY_AND_COLLECTION",
                       "Both 'Category' and 'Collection' are present and both feed the Collection field "
                       "[unverified which value Shopify keeps]. Keep only Collection.", 1, "Category, Collection")
    return fmap


def delimiter_suspect(header: list[str]) -> bool:
    return len(header) == 1 and (";" in header[0] or "\t" in header[0])


# ---------------------------------------------------------------------------
# Row checks
# ---------------------------------------------------------------------------


class RowView:
    """Read cells by canonical field key."""

    def __init__(self, fmap: dict[str, list[int]]):
        self.idx = {k: v[0] for k, v in fmap.items()}
        self.variant_idx = [i for k, i in self.idx.items()
                            if k in VARIANT_KEYS or k.split(":")[0] in VARIANT_FAMILIES]
        self.image_idx = [i for k, i in self.idx.items() if k in IMAGE_KEYS]

    def get(self, cells: list[str], key: str) -> str:
        i = self.idx.get(key)
        if i is None or i >= len(cells):
            return ""
        return cells[i]

    def has(self, key: str) -> bool:
        return key in self.idx

    def kind(self, cells: list[str]) -> str:
        if any(i < len(cells) and cells[i] for i in self.variant_idx):
            return "variant"
        handle_i = self.idx.get("handle")
        if any(i < len(cells) and cells[i] for i in self.image_idx) and not self.get(cells, "title"):
            others = [c for j, c in enumerate(cells) if c and j != handle_i and j not in self.image_idx]
            if not others:
                return "image"
        if any(c for j, c in enumerate(cells) if j != handle_i):
            return "product"
        return "handle_only"


def option_key(view: RowView, cells: list[str]) -> tuple[str, str, str]:
    return (view.get(cells, "option1_value"), view.get(cells, "option2_value"), view.get(cells, "option3_value"))


def check_identifier(result: Result, row: int, col: str, value: str, gtin_like: bool,
                     majority_len: int | None) -> None:
    tokens = [value]
    if col.strip().lower() == "barcodes":
        tokens = split_barcodes(value)
        if len(tokens) > 20:
            result.add(WARNING, "BARCODES_TOO_MANY", f"{len(tokens)} barcodes in one cell; Shopify allows up to 20.", row, col, value)
        tokens = [BARCODE_PREFIX_RE.sub("", t) for t in tokens]
    for tok in tokens:
        if SCI_RE.match(tok):
            result.add(ERROR, "SCI_NOTATION_ID",
                       f"Spreadsheet scientific notation. {describe_sci(tok)} This tool will not guess the missing digits. "
                       "Re-export from Shopify or the supplier and open it with this column set to Text (or use a text "
                       "editor / Google Sheets with plain-text columns).", row, col, tok)
            continue
        if FLOAT_SUFFIX_RE.match(tok):
            result.add(WARNING, "FLOAT_SUFFIX_ID",
                       "The ID ends in '.0', which a spreadsheet adds when it stores the ID as a number. Leading zeros may "
                       "also be gone. Restore it from the source file rather than editing by hand.", row, col, tok)
            continue
        if DIGITS_RE.match(tok) and len(tok) > EXCEL_MAX_DIGITS and set(tok[EXCEL_MAX_DIGITS:]) == {"0"}:
            result.add(WARNING, "EXCEL_PRECISION_LOST",
                       f"{len(tok)} digits and everything after digit {EXCEL_MAX_DIGITS} is 0. Excel stores numbers with "
                       f"{EXCEL_MAX_DIGITS} significant digits, so a longer ID saved from Excel ends in zeros and the real "
                       "digits are gone. Not changed: restore it from the source (ignore if the ID really ends in zeros).",
                       row, col, tok)
            continue
        if gtin_like and DIGITS_RE.match(tok):
            n = len(tok)
            if n in GTIN_LENGTHS:
                if not gtin_is_valid(tok):
                    result.add(WARNING, "GTIN_CHECK_DIGIT",
                               f"{n} digits, but the GS1 check digit does not match. Fine for an internal code; wrong if this "
                               "is meant to be a GTIN/UPC/EAN.", row, col, tok)
                continue
            target = next((L for L in GTIN_LENGTHS if L > n), None)
            if target and n >= 6 and gtin_is_valid(tok):
                candidate = tok.rjust(target, "0")
                extra = (f" Most numeric barcodes in this column have {majority_len} digits."
                         if majority_len and majority_len != n else "")
                result.add(WARNING, "LEADING_ZERO_LOST",
                           f"Likely lost leading zero(s): {n} digits is not a GTIN length, and zero-padding to {target} digits "
                           f"({candidate}) gives a valid check digit.{extra} Not changed: confirm against the packaging or "
                           "supplier sheet and re-export with the column as Text.", row, col, tok)
            else:
                result.add(WARNING, "GTIN_LENGTH",
                           f"{n} digits is not a GTIN length (8, 12, 13 or 14) and zero-padding does not give a valid check "
                           "digit. Check the source.", row, col, tok)


def run_row_checks(header: list[str], rows: list[Row], fmap: dict[str, list[int]], result: Result) -> RowView:
    view = RowView(fmap)
    ncols = len(header)

    id_cols: list[tuple[int, str, bool]] = []
    for col in result.columns:
        if col.key is None and not ID_HEADER_RE.search(col.name):
            continue
        is_id = col.key in ("sku", "barcode") or bool(ID_HEADER_RE.search(col.name))
        if col.key and col.key.startswith(("market_", "metafield:")) and not ID_HEADER_RE.search(col.name):
            is_id = False
        if is_id:
            gtin_like = col.key == "barcode" or bool(GTIN_HEADER_RE.search(col.name))
            id_cols.append((col.index, col.name, gtin_like))

    # Majority length of numeric barcodes per GTIN-like column
    majority: dict[int, int | None] = {}
    for ci, name, gtin_like in id_cols:
        if not gtin_like:
            continue
        lengths = Counter()
        for r in rows:
            if ci < len(r.cells):
                for tok in split_barcodes(r.cells[ci]):
                    tok = BARCODE_PREFIX_RE.sub("", tok)
                    if DIGITS_RE.match(tok):
                        lengths[len(tok)] += 1
        majority[ci] = None
        if lengths:
            length, cnt = lengths.most_common(1)[0]
            if cnt * 2 > sum(lengths.values()):
                majority[ci] = length

    # SKU leading-zero heuristic
    sku_i = view.idx.get("sku")
    sku_mode_len = None
    if sku_i is not None:
        numeric = [r.cells[sku_i] for r in rows if sku_i < len(r.cells) and DIGITS_RE.match(r.cells[sku_i])]
        if len(numeric) >= 3:
            length, cnt = Counter(len(s) for s in numeric).most_common(1)[0]
            if cnt / len(numeric) >= 0.5 and any(s.startswith("0") and len(s) == length for s in numeric):
                sku_mode_len = length

    option_value_idx = [view.idx[k] for k in ("option1_value", "option2_value", "option3_value") if k in view.idx]
    date_check_idx = option_value_idx + ([sku_i] if sku_i is not None else [])

    price_cols = [(c.index, c.name) for c in result.columns
                  if c.key and (c.key in PRICE_KEYS or c.key.split(":")[0] in PRICE_FAMILIES)]
    bool_cols = [(c.index, c.name) for c in result.columns
                 if c.key and (c.key in BOOL_KEYS or c.key.split(":")[0] in BOOL_FAMILIES)]

    image_count = 0
    for r in rows:
        cells = r.cells
        num = r.num
        if len(cells) != ncols:
            result.add(ERROR, "RAGGED_ROW",
                       f"Row has {len(cells)} cells but the header has {ncols}. Usually a quoting problem or an extra comma. "
                       "Values were written as they are; fix the row in the source.", num, None)

        def name(i: int) -> str:
            return header[i] if i < ncols and header[i] else f"(column {i + 1})"

        # Text quality on every cell
        for ci, v in enumerate(cells):
            if not v:
                continue
            if "\ufffd" in v:
                result.add(WARNING, "REPLACEMENT_CHAR",
                           "Contains the Unicode replacement character; the original character was lost before this file was "
                           "made. Restore the text from the source.", num, name(ci), v)
            fixed = repair_mojibake(v)
            if fixed:
                result.add(WARNING, "MOJIBAKE",
                           f"Looks garbled (UTF-8 read as Windows-1252). Probably meant: {fixed!r}. Not changed: fix it in "
                           "the source and save as CSV UTF-8.", num, name(ci), v)
            elif fixed == "":
                result.add(WARNING, "MOJIBAKE", "Looks garbled (UTF-8 read as Windows-1252). Check this text in the source.",
                           num, name(ci), v)
            if len(v) >= 2 and v[0] in "\u201c\u201e" and v[-1] in "\u201d\u201c":
                result.add(WARNING, "SMART_QUOTES",
                           "The whole cell is wrapped in curly quotes. Shopify lists spreadsheet curly quotes as a cause of "
                           "quoting errors; use straight quotes or none.", num, name(ci), v)
            if len(v) == EXCEL_MAX_CELL_CHARS:
                result.add(WARNING, "EXCEL_CELL_LIMIT",
                           f"Exactly {EXCEL_MAX_CELL_CHARS:,} characters, which is Excel's maximum cell length. If this file "
                           "went through Excel, the end of the text was probably cut off [unverified in this project: Excel "
                           "itself was not tested]. Compare with the source.", num, name(ci), v)

        kind = view.kind(cells)
        handle = view.get(cells, "handle")
        title = view.get(cells, "title")

        if view.has("handle"):
            if not handle:
                if title:
                    result.add(WARNING, "MISSING_HANDLE_HAS_TITLE",
                               "No handle. For a brand-new single-row product Shopify can create one from the Title, but updates "
                               "and any extra variant or image rows need the handle.", num, name(view.idx["handle"]))
                elif kind != "handle_only":
                    result.add(ERROR, "EMPTY_HANDLE",
                               f"This {kind} row has data but no handle, so Shopify cannot attach it to a product. Copy the "
                               "product's handle into this row.", num, name(view.idx["handle"]))
            else:
                if any(ch.isspace() for ch in handle):
                    result.add(ERROR, "HANDLE_HAS_SPACES", "Shopify handles can't contain spaces. Use dashes.",
                               num, name(view.idx["handle"]), handle)
                elif not handle_chars_ok(handle):
                    result.add(WARNING, "HANDLE_UNUSUAL_CHARS",
                               "Contains characters other than letters, numbers and dashes, which is what Shopify documents for handles.",
                               num, name(view.idx["handle"]), handle)
                if kind == "handle_only":
                    result.add(WARNING, "HANDLE_ONLY_ROW", "Row has a handle and nothing else. Remove it or fill it in.",
                               num, name(view.idx["handle"]), handle)
        if kind == "image":
            image_count += 1

        # Identifier columns
        for ci, cname, gtin_like in id_cols:
            if ci < len(cells) and cells[ci]:
                check_identifier(result, num, cname, cells[ci], gtin_like, majority.get(ci))
        if sku_mode_len and sku_i is not None and sku_i < len(cells):
            s = cells[sku_i]
            if DIGITS_RE.match(s) and len(s) < sku_mode_len:
                result.add(WARNING, "SKU_LEADING_ZERO_SUSPECT",
                           f"Numeric SKU with {len(s)} digits while most numeric SKUs have {sku_mode_len} and start with 0. "
                           "A spreadsheet may have dropped leading zeros. Not changed: check the source.", num, name(sku_i), s)

        # Dates created by spreadsheets
        for ci in date_check_idx:
            if ci < len(cells) and cells[ci] and looks_like_date(cells[ci]):
                result.add(WARNING, "DATE_CONVERTED",
                           "Looks like a date. Spreadsheets turn sizes such as 3/1, 1-3 or 10-12 into dates such as 1-Mar or "
                           "12-Oct. The original cannot be read back reliably from this value; restore it from the source. "
                           "Ignore this if the value really is a date.", num, name(ci), cells[ci])
        for ci in option_value_idx:
            if ci < len(cells) and SCI_RE.match(cells[ci]):
                result.add(WARNING, "SCI_NOTATION_OTHER",
                           "Option value looks like spreadsheet scientific notation. Check the source.", num, name(ci), cells[ci])

        # Option structure
        o1, o2, o3 = option_key(view, cells)
        if (o2 and not o1) or (o3 and not o2):
            result.add(WARNING, "OPTION_GAP", "A later option value is filled while an earlier one is empty.", num,
                       "Option1/2/3 value", f"{o1!r}, {o2!r}, {o3!r}")

        # Prices
        for ci, cname in price_cols:
            if ci >= len(cells):
                continue
            v = cells[ci]
            if not v:
                continue
            if v.startswith("-") and PRICE_RE.match(v[1:]):
                result.add(ERROR, "PRICE_NEGATIVE", "Negative price.", num, cname, v)
            elif not PRICE_RE.match(v):
                hint = []
                if re.search(r"[$€£¥]|[A-Za-z]{3}", v):
                    hint.append("remove the currency symbol/code")
                if re.match(r"^\d+,\d{1,2}$", v):
                    hint.append("use a dot as decimal separator")
                if re.search(r"\d,\d{3}", v):
                    hint.append("remove the thousands separator")
                if SCI_RE.match(v):
                    hint.append("the value is in scientific notation")
                extra = f" Hint: {'; '.join(hint)}." if hint else ""
                result.add(ERROR, "PRICE_NOT_NUMERIC",
                           f"Shopify expects only the amount, without currency symbol (for example 19.99).{extra} Not changed.",
                           num, cname, v)
        if view.has("price") and kind == "variant" and not view.get(cells, "price"):
            result.add(WARNING, "PRICE_BLANK", "Variant row with a blank price. Shopify's docs say a blank price defaults to 0.00.",
                       num, name(view.idx["price"]))

        # Inventory
        qty = view.get(cells, "inventory_qty")
        if qty:
            if not INT_RE.match(qty):
                result.add(ERROR, "INVENTORY_NOT_INTEGER", "Inventory quantity must be a whole number.", num,
                           name(view.idx["inventory_qty"]), qty)
            elif int(qty) < 0:
                result.add(WARNING, "INVENTORY_NEGATIVE",
                           "Negative stock. Shopify shows negative levels when overselling is allowed, but in an import this is "
                           "usually a data mistake. Note: this column only applies to single-location stores.",
                           num, name(view.idx["inventory_qty"]), qty)
        tracker = view.get(cells, "inventory_tracker")
        if tracker and tracker not in TRACKER_VALUES:
            result.add(WARNING, "INVENTORY_TRACKER_INVALID", "Not one of the documented tracker values.", num,
                       name(view.idx["inventory_tracker"]), tracker)
        if tracker == "shopify" and view.has("inventory_qty") and not qty and kind == "variant":
            result.add(WARNING, "INVENTORY_BLANK_TRACKED",
                       "Tracked by Shopify but quantity is blank. Shopify's troubleshooting page lists 'Inventory quantity "
                       "can't be blank' for this case.", num, name(view.idx["inventory_qty"]))
        policy = view.get(cells, "inventory_policy")
        if policy and policy not in POLICY_VALUES:
            if policy.lower() in POLICY_VALUES:
                result.add(WARNING, "INVENTORY_POLICY_INVALID", "Documented values are lowercase deny or continue.", num,
                           name(view.idx["inventory_policy"]), policy)
            else:
                result.add(ERROR, "INVENTORY_POLICY_INVALID",
                           "Must be deny or continue (Shopify error: 'Inventory policy is not included in the list').", num,
                           name(view.idx["inventory_policy"]), policy)
        fs = view.get(cells, "fulfillment_service")
        if fs and not FULFILLMENT_RE.match(fs):
            result.add(WARNING, "FULFILLMENT_INVALID",
                       "Use manual, a documented service, or a custom service name in lowercase with dashes instead of spaces.",
                       num, name(view.idx["fulfillment_service"]), fs)
        unit = view.get(cells, "weight_unit")
        if unit and unit not in WEIGHT_UNITS:
            result.add(WARNING, "WEIGHT_UNIT_INVALID", "Documented values: g, kg, lb, oz.", num, name(view.idx["weight_unit"]), unit)
        grams = view.get(cells, "grams")
        if grams and not PRICE_RE.match(grams):
            result.add(WARNING, "GRAMS_NOT_NUMERIC", "Weight should be a plain number of grams.", num, name(view.idx["grams"]), grams)

        # Booleans and status
        for ci, cname in bool_cols:
            if ci < len(cells) and cells[ci]:
                v = cells[ci]
                if v in ("true", "false"):
                    continue
                if v.lower() in ("true", "false"):
                    result.add(INFO, "BOOLEAN_CASE",
                               "Uppercase boolean, typical after Excel. Shopify documents lowercase true/false "
                               "[unverified whether uppercase is rejected].", num, cname, v)
                else:
                    result.add(WARNING, "BOOLEAN_INVALID", "Expected true or false.", num, cname, v)
        status = view.get(cells, "status")
        if status and status not in STATUS_VALUES:
            sev = INFO if status.lower() in STATUS_VALUES else WARNING
            result.add(sev, "STATUS_INVALID", "Documented values: active, draft, archived (lowercase).", num,
                       name(view.idx["status"]), status)

        # Category, type
        pc = view.get(cells, "product_category")
        if pc and " > " not in pc and not TAXONOMY_ID_RE.match(pc):
            result.add(WARNING, "PRODUCT_CATEGORY_FORMAT",
                       "Not a full taxonomy breadcrumb (A > B > C) or a category ID (like hg-15-1-2). Shopify reports "
                       "'Not a valid product category' unless the value matches its Standard Product Taxonomy exactly. "
                       "Only valid as is if it is a top-level category name. This tool cannot check values against the "
                       "taxonomy offline.", num, name(view.idx["product_category"]), pc)
        ptype = view.get(cells, "type")
        if ptype and (" > " in ptype or (TAXONOMY_ID_RE.match(ptype) and "-" in ptype)):
            result.add(WARNING, "TYPE_LOOKS_LIKE_TAXONOMY",
                       "Type is a free label for your own use. A taxonomy path or ID belongs in 'Product category'.",
                       num, name(view.idx["type"]), ptype)

        # Images
        for key in ("image_src", "variant_image"):
            v = view.get(cells, key)
            if v and not re.match(r"^https?://", v, re.I):
                result.add(WARNING, "IMAGE_URL_INVALID",
                           "Image URL must be a full public http(s) address; Shopify downloads the image during import.",
                           num, name(view.idx[key]), v)
        pos = view.get(cells, "image_position")
        if pos and (not DIGITS_RE.match(pos) or int(pos) < 1):
            result.add(WARNING, "IMAGE_POSITION_INVALID", "Image position should be 1, 2, 3...", num,
                       name(view.idx["image_position"]), pos)

    if image_count:
        result.add(INFO, "IMAGE_ROW",
                   f"{image_count} row(s) only add extra product images (handle plus image columns). That is the normal "
                   "Shopify layout: one row per image.", None, None)
    return view


# ---------------------------------------------------------------------------
# Product (handle) checks
# ---------------------------------------------------------------------------


def group_rows(view: RowView, rows: list[Row]) -> dict[str, list[Row]]:
    groups: dict[str, list[Row]] = {}
    for r in rows:
        h = view.get(r.cells, "handle")
        if h:
            groups.setdefault(h, []).append(r)
    return groups


def run_group_checks(header: list[str], rows: list[Row], view: RowView, result: Result) -> dict[str, list[Row]]:
    if not view.has("handle"):
        result.stats.update(products=None, variant_rows=sum(1 for r in rows if view.kind(r.cells) == "variant"))
        untitled = [r.num for r in rows if not view.get(r.cells, "title")]
        if untitled:
            shown = ", ".join(map(str, untitled[:20])) + (" ..." if len(untitled) > 20 else "")
            result.add(ERROR, "REQUIRED_COLUMN_MISSING",
                       f"There is no handle column, and rows {shown} have no Title, so Shopify has no way to attach them to "
                       "a product. Add the URL handle column from a Shopify export.", untitled[0], "URL handle")
        return {}
    groups = group_rows(view, rows)
    hname = header[view.idx["handle"]]

    # Contiguity
    seen_closed: set[str] = set()
    prev = None
    reported: set[str] = set()
    for r in rows:
        h = view.get(r.cells, "handle")
        if not h:
            continue
        if h != prev:
            if h in seen_closed and h not in reported:
                reported.add(h)
                nums = ", ".join(str(x.num) for x in groups[h])
                result.add(WARNING, "HANDLE_NOT_CONTIGUOUS",
                           f"Rows for this handle are not next to each other (rows {nums}). Shopify's export guide warns that "
                           "sorting a product CSV in a spreadsheet can separate variants and image URLs from their product. "
                           "Put all rows of a product together, starting with the row that has the Title.", r.num, hname, h)
            if prev is not None:
                seen_closed.add(prev)
            prev = h

    variant_rows_total = 0
    for h, grows in groups.items():
        first = grows[0]
        if view.has("title") and not view.get(first.cells, "title"):
            result.add(ERROR, "FIRST_ROW_NO_TITLE",
                       "The first row of this product has no Title. Shopify ignores such lines with 'did not contain product "
                       "data'. Put the Title on the product's first row.", first.num, header[view.idx["title"]], h)
        titles = {view.get(r.cells, "title") for r in grows} - {""}
        if len(titles) > 1:
            rows_t = ", ".join(f"{r.num}={view.get(r.cells, 'title')!r}" for r in grows if view.get(r.cells, "title"))
            result.add(ERROR, "HANDLE_TITLE_CONFLICT",
                       f"Different titles under one handle ({rows_t}). Two products probably share a handle; each product "
                       "needs a unique handle.", grows[1].num, hname, h)
        if view.has("status") and not view.get(first.cells, "status"):
            result.add(WARNING, "STATUS_BLANK", "Status column is present but blank on the product's first row; Shopify says it "
                       "needs a value when the column is present.", first.num, header[view.idx["status"]], h)

        # Option names
        for n in (1, 2, 3):
            key = f"option{n}_name"
            vals = [(r.num, view.get(r.cells, key)) for r in grows if view.get(r.cells, key)]
            distinct = {v for _, v in vals}
            if len(distinct) > 1:
                detail = ", ".join(f"row {num}: {v!r}" for num, v in vals)
                result.add(WARNING, "OPTION_NAME_INCONSISTENT",
                           f"Option{n} name differs inside one product ({detail}). Use one spelling for every row.",
                           vals[0][0], header[view.idx[key]] if key in view.idx else key, h)
            has_values = any(view.get(r.cells, f"option{n}_value") for r in grows)
            if has_values and not vals and view.has(f"option{n}_value"):
                result.add(WARNING, "OPTION_VALUE_WITHOUT_NAME",
                           f"Option{n} values are filled but no row of this product has an Option{n} name.",
                           first.num, header[view.idx[f"option{n}_value"]], h)

        # Duplicate variants
        vrows = [r for r in grows if view.kind(r.cells) == "variant"]
        variant_rows_total += len(vrows)
        any_options = any(view.get(r.cells, "option1_value") for r in vrows)
        exact: dict[tuple, list[int]] = {}
        folded: dict[tuple, list[tuple[int, tuple]]] = {}
        for r in vrows:
            k = option_key(view, r.cells)
            if any_options and not k[0]:
                result.add(WARNING, "OPTION_VALUE_MISSING",
                           "Variant row with no Option1 value while other variants of this product have one.", r.num,
                           header[view.idx["option1_value"]] if "option1_value" in view.idx else None, h)
            exact.setdefault(k, []).append(r.num)
            fk = tuple(" ".join(x.split()).casefold() for x in k)
            folded.setdefault(fk, []).append((r.num, k))
        for k, nums in exact.items():
            if len(nums) > 1:
                shown = " / ".join(x for x in k if x) or "(no option values)"
                result.add(ERROR, "DUPLICATE_VARIANT",
                           f"Duplicate variant '{shown}' in rows {', '.join(map(str, nums))}. Shopify rejects this with "
                           "'Validation failed: options are not unique'. Remove or correct the duplicate.", nums[1],
                           "Option1/2/3 value", h)
        for fk, items in folded.items():
            distinct = {k for _, k in items}
            if len(distinct) > 1:
                nums = ", ".join(str(n) for n, _ in items)
                shown = "; ".join(" / ".join(x for x in k if x) for k in sorted(distinct))
                result.add(WARNING, "DUPLICATE_VARIANT_CASE",
                           f"Option values differ only by case or spacing in rows {nums} ({shown}). Shoppers would see two "
                           "near-identical choices [unverified whether Shopify treats them as duplicates].",
                           items[1][0], "Option1/2/3 value", h)

    result.stats.update(products=len(groups), variant_rows=variant_rows_total)
    return groups


# ---------------------------------------------------------------------------
# Baseline comparison
# ---------------------------------------------------------------------------


def _normalize_default(key: tuple[str, str, str]) -> tuple[str, str, str]:
    if key == ("Default Title", "", ""):
        return ("", "", "")
    return key


def product_index(header: list[str], rows: list[Row], fmap: dict[str, list[int]]) -> dict[str, dict]:
    view = RowView(fmap)
    index: dict[str, dict] = {}
    for r in rows:
        h = view.get(r.cells, "handle")
        if not h:
            continue
        p = index.setdefault(h, {"names": ["", "", ""], "variants": {}, "first_row": r.num})
        for n in (1, 2, 3):
            nm = view.get(r.cells, f"option{n}_name")
            if nm and not p["names"][n - 1]:
                p["names"][n - 1] = nm
        if view.kind(r.cells) == "variant":
            k = _normalize_default(option_key(view, r.cells))
            p["variants"].setdefault(k, {"sku": view.get(r.cells, "sku"), "row": r.num})
    for p in index.values():
        if p["names"][0] == "Title" and all(k == ("", "", "") for k in p["variants"]):
            p["names"][0] = ""
    return index


def fmt_key(k: tuple[str, str, str]) -> str:
    shown = " / ".join(x for x in k if x)
    return shown or "(default variant)"


def compare_baseline(baseline_path: Path, header: list[str], rows: list[Row], fmap: dict[str, list[int]],
                     result: Result) -> None:
    base = Result(input_name=baseline_path.name)
    records = load_records(baseline_path, base)
    b_header, b_rows = apply_safe_fixes(records, base)
    b_fmap = analyze_header(b_header, base)
    result.baseline_name = baseline_path.name
    if "handle" not in b_fmap or "handle" not in fmap:
        result.add(ERROR, "BASELINE_NO_HANDLE", "Baseline comparison needs a handle column in both files.", None, None)
        return
    old = product_index(b_header, b_rows, b_fmap)
    new = product_index(header, rows, fmap)
    new_has_option_cols = "option1_value" in fmap
    hname = header[fmap["handle"][0]]

    for h, bp in old.items():
        if h not in new:
            result.add(INFO, "BASELINE_PRODUCT_NOT_IN_FILE",
                       "In the baseline export but not in this file. Rows not in the file are not part of this import.",
                       None, hname, h)
            continue
        np_ = new[h]
        b_has_options = any(bp["names"]) or any(k != ("", "", "") for k in bp["variants"])
        if b_has_options and not new_has_option_cols:
            result.add(WARNING, "BASELINE_OPTION_COLUMNS_REMOVED",
                       "The baseline has variant options for this product but the new file has no Option1 columns. Shopify's "
                       "CSV guide says that without the Option1 name and Option1 value columns a new default variant is "
                       "created and existing variants are deleted, and its import guide says the variant option is deleted "
                       "on an overwrite import.", np_["first_row"], hname, h)
            continue
        for n in range(3):
            bn, nn = bp["names"][n], np_["names"][n]
            if bn and nn and bn != nn:
                result.add(WARNING, "BASELINE_OPTION_NAME_CHANGED",
                           f"Option{n + 1} name changed from {bn!r} (baseline row {bp['first_row']}) to {nn!r}. "
                           "[unverified whether renaming only the option name changes variant IDs; Shopify documents the "
                           "deletion for changed option values.] Test on a dev store first.",
                           np_["first_row"], f"Option{n + 1} name", h)
        added = {k: v for k, v in np_["variants"].items() if k not in bp["variants"]}
        by_sku = {v["sku"]: k for k, v in added.items() if v["sku"]}
        matched_new: set[tuple] = set()
        for k, bv in bp["variants"].items():
            if k in np_["variants"]:
                continue
            sku = bv["sku"]
            if sku and sku in by_sku:
                nk = by_sku[sku]
                matched_new.add(nk)
                result.add(WARNING, "BASELINE_OPTION_VALUES_CHANGED",
                           f"SKU {sku!r}: options were {fmt_key(k)!r} (baseline row {bv['row']}), now {fmt_key(nk)!r}. "
                           "Importing with 'Overwrite products with matching handles' deletes this variant's ID and creates "
                           "a new one.", added[nk]["row"], "Option1/2/3 value", h)
            else:
                maybe = ", ".join(repr(fmt_key(x)) for x in added if x not in matched_new) or "none"
                result.add(WARNING, "BASELINE_VARIANT_MISSING",
                           f"Variant {fmt_key(k)!r} (baseline row {bv['row']}, SKU {sku!r}) is not in the new file with the "
                           f"same option values. New option combinations in this product: {maybe}. If it was renamed, its "
                           "variant ID will be replaced; if it was left out, Shopify's docs do not say what an overwrite "
                           "import does with it [unverified].", np_["first_row"], "Option1/2/3 value", h)
        for k, v in added.items():
            if k not in matched_new:
                result.add(INFO, "BASELINE_NEW_VARIANT", f"New variant {fmt_key(k)!r}; Shopify will create it with a new ID.",
                           v["row"], "Option1/2/3 value", h)
        # A SKU that now sits on a different, still existing option combination (e.g. one column sorted in a spreadsheet)
        base_key_of_sku = {bv["sku"]: k for k, bv in bp["variants"].items() if bv["sku"]}
        for k, v in np_["variants"].items():
            sku = v["sku"]
            old_k = base_key_of_sku.get(sku) if sku else None
            if old_k is None or old_k == k or k not in bp["variants"] or old_k not in np_["variants"]:
                continue
            result.add(WARNING, "BASELINE_SKU_MOVED",
                       f"SKU {sku!r} was on variant {fmt_key(old_k)!r} in the baseline (row {bp['variants'][old_k]['row']}) and "
                       f"is now on {fmt_key(k)!r}. Both option combinations still exist, so this row's SKU, barcode, price and "
                       f"stock would most likely be written to the {fmt_key(k)!r} variant [unverified: Shopify's docs do not "
                       "say how rows are matched to existing variants]. Typical after sorting one column in a spreadsheet. "
                       "Check that this is intended.", v["row"], "SKU", h)
    for h, np_ in new.items():
        if h not in old:
            result.add(INFO, "BASELINE_NEW_PRODUCT", "Handle not in the baseline export: this will be a new product.",
                       np_["first_row"], hname, h)


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def split_blocks(view: RowView | None, rows: list[Row]) -> list[list[int]]:
    """Group row positions into contiguous product blocks (rows without a handle stay with the block above).

    Without a handle column every row is its own product, so every row is its own block.
    """
    if view is None or not view.has("handle"):
        return [[i] for i in range(len(rows))]
    blocks: list[list[int]] = []
    prev = object()
    for i, r in enumerate(rows):
        h = view.get(r.cells, "handle") if view else ""
        if blocks and (not h or h == prev):
            blocks[-1].append(i)
        else:
            blocks.append([i])
        if h:
            prev = h
    return blocks


def write_bytes(path: Path, text: str, bom: bool) -> bytes:
    data = (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def verify_written(path: Path, expected_header: list[str], expected_rows: list[list[str]]) -> bool:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    records = list(csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True))
    return records == [expected_header] + expected_rows


def plan_and_write(result: Result, view: RowView | None, out: Path | None, bom: bool, split: bool,
                   split_max: int, protect: list[Path] | None = None) -> None:
    header = result.header
    rows = result.rows
    header_text, row_texts = serialize_rows(header, [r.cells for r in rows])
    bom_len = 3 if bom else 0
    header_bytes = len(header_text.encode("utf-8"))
    row_bytes = [len(t.encode("utf-8")) for t in row_texts]
    total = bom_len + header_bytes + sum(row_bytes)
    result.serialized_bytes = total
    over = total > SHOPIFY_MAX_BYTES

    parts: list[list[int]] = [list(range(len(rows)))]
    if split:
        if total <= split_max:
            result.add(INFO, "SPLIT_NOT_NEEDED", f"Output is {total:,} bytes, under the part size of {split_max:,} bytes.")
        elif any(i.code == "HANDLE_NOT_CONTIGUOUS" for i in result.issues):
            result.add(ERROR, "SPLIT_NOT_CONTIGUOUS",
                       "Cannot split safely: some products' rows are not next to each other (see HANDLE_NOT_CONTIGUOUS). "
                       "Fix the order in the source first. One unsplit file was written.")
        else:
            blocks = split_blocks(view, rows)
            parts = []
            current: list[int] = []
            size = bom_len + header_bytes
            too_big = False
            for block in blocks:
                bsize = sum(row_bytes[i] for i in block)
                if bom_len + header_bytes + bsize > split_max:
                    too_big = True
                    h = view.get(rows[block[0]].cells, "handle") if view else ""
                    result.add(ERROR, "SPLIT_GROUP_TOO_LARGE",
                               f"Product rows {rows[block[0]].num}-{rows[block[-1]].num} alone are {bsize:,} bytes, more than "
                               f"the part size {split_max:,}.", rows[block[0]].num, None, h)
                if current and size + bsize > split_max:
                    parts.append(current)
                    current, size = [], bom_len + header_bytes
                current.extend(block)
                size += bsize
            if current:
                parts.append(current)
            if not too_big:
                over = False
    if over:
        result.add(ERROR, "FILE_TOO_LARGE",
                   f"The cleaned file is {total:,} bytes. Shopify's import guide says a product CSV can't exceed 15 MB "
                   f"(this tool uses {SHOPIFY_MAX_BYTES:,} bytes as the limit because Shopify does not define MB). "
                   "Run again with --split to write several files without splitting any product.")

    if out is None:
        return
    targets: list[tuple[Path, list[int]]]
    if len(parts) == 1:
        targets = [(out, parts[0])]
    else:
        targets = [(out.with_name(f"{out.stem}.part{n:02d}{out.suffix}"), idxs) for n, idxs in enumerate(parts, start=1)]
    for path, _ in targets:
        for src in protect or []:
            if same_path(path, src):
                result.add(ERROR, "OUTPUT_COLLISION",
                           f"The output {path.name} would overwrite the source file {src.name}. Nothing was written. "
                           "Choose a different --out name.")
                return
    ok = True
    for path, idxs in targets:
        text = header_text + "".join(row_texts[i] for i in idxs)
        data = write_bytes(path, text, bom)
        handles = {view.get(rows[i].cells, "handle") for i in idxs} - {""} if view else set()
        result.outputs.append({
            "path": str(path), "name": path.name, "bytes": len(data), "sha256": sha256_bytes(data), "bom": bom,
            "rows": len(idxs), "products": len(handles),
            "first_row": rows[idxs[0]].num if idxs else None, "last_row": rows[idxs[-1]].num if idxs else None,
        })
        ok = ok and verify_written(path, header, [rows[i].cells for i in idxs])
    if len(targets) > 1:
        result.add(INFO, "SPLIT_WRITTEN",
                   f"Wrote {len(targets)} files of at most {split_max:,} bytes each. No product's rows are split across files. "
                   "Import them one at a time.")
    result.integrity = "passed" if ok else "FAILED"
    if not ok:
        result.add(ERROR, "INTEGRITY_FAILED", "Re-reading the written file did not reproduce the expected cells. Do not use it.")

    # Old parts (or an old unsplit file) from an earlier run could be imported by mistake. Report, never delete.
    written = {os.path.normcase(str(p.resolve())) for p, _ in targets}
    pattern = part_pattern(out)
    old: list[str] = []
    if out.parent.is_dir():
        for f in sorted(out.parent.iterdir()):
            looks_like_output = bool(pattern.fullmatch(f.name)) or (len(targets) > 1 and f.name.lower() == out.name.lower())
            if (looks_like_output and f.is_file() and os.path.normcase(str(f.resolve())) not in written
                    and not any(same_path(f, src) for src in protect or [])):
                old.append(f.name)
    if old:
        shown = ", ".join(old[:10]) + (" ..." if len(old) > 10 else "")
        result.add(WARNING, "OLD_OUTPUT_FILES",
                   f"These files next to the output were not written by this run and look like output of an earlier run: "
                   f"{shown}. Delete or move them so an old file is not imported by mistake.")


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def run(input_path: Path, out: Path | None = None, baseline: Path | None = None, bom: bool = False,
        split: bool = False, split_max: int = DEFAULT_SPLIT_MAX_BYTES, strict: bool = False,
        protect: list[Path] | None = None) -> Result:
    """Check `input_path`; write the cleaned CSV to `out` if given.

    The input and baseline files are always protected from being overwritten; `protect` adds more paths.
    """
    result = Result(input_name=input_path.name)
    protected = [input_path] + ([baseline] if baseline is not None else []) + list(protect or [])
    try:
        records = load_records(input_path, result)
        header, rows = apply_safe_fixes(records, result)
        result.header, result.rows = header, rows
        fmap = analyze_header(header, result)
        view = run_row_checks(header, rows, fmap, result)
        run_group_checks(header, rows, view, result)
        result.stats["data_rows"] = len(rows)
        if not rows:
            result.add(WARNING, "NO_DATA_ROWS", "The file has a header but no product rows.")
        result.stats["image_rows"] = sum(1 for r in rows if view.kind(r.cells) == "image")
        if baseline is not None:
            try:
                compare_baseline(baseline, header, rows, fmap, result)
            except FatalInputError as exc:
                result.baseline_name = baseline.name
                result.add(ERROR, "BASELINE_UNREADABLE", f"The baseline file could not be read: {exc}")
        plan_and_write(result, view, out, bom, split, split_max, protected)
    except FatalInputError as exc:
        result.fatal = str(exc)
        result.add(ERROR, "FATAL_PARSE", str(exc))
        result.exit_code = EXIT_FATAL
        return result
    errors = result.count(ERROR)
    warnings = result.count(WARNING)
    # Variant ID risks are warnings in the report but fail the run: the damage is not reversible.
    risky = bool(loud_issues(result))
    result.exit_code = EXIT_ISSUES if errors or risky or (strict and warnings) else EXIT_OK
    return result


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def code_span(value: str | None, limit: int = 80) -> str:
    if value is None:
        return ""
    s = visible(json.dumps(value, ensure_ascii=False))
    if len(s) > limit:
        keep = (limit - 10) // 2
        s = f"{s[:keep]} ... {s[-keep:]} ({len(value)} chars)"
    s = s.replace("|", "\\|")
    # The fence must be longer than any run of backticks inside, or the value could close the code span early
    # and the rest would be rendered as Markdown/HTML.
    longest = max((len(run) for run in re.findall(r"`+", s)), default=0)
    if longest:
        fence = "`" * (longest + 1)
        return f"{fence} {s} {fence}"
    return f"`{s}`"


def md(text: str | None) -> str:
    """Plain text for a Markdown table cell: CSV values in messages can't open HTML tags, links or code spans."""
    if text is None:
        return ""
    return MD_SPECIAL_RE.sub(r"\\\1", visible(text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")))


def sorted_issues(issues: list[Issue]) -> list[Issue]:
    return sorted(issues, key=lambda i: (i.row if i.row is not None else 0, SEVERITY_RANK[i.severity], i.code))


def loud_issues(result: Result) -> list[Issue]:
    return [i for i in result.issues if i.code in LOUD_CODES]


LOUD_TEXT = (
    "Shopify's import guide (checked {date}) says that when you import with **Overwrite products with matching "
    "handles**, changing Option1 value, Option2 value or Option3 value data deletes the existing variant IDs and creates "
    "new ones, and it warns that changed variant IDs can break third-party dependencies on them. Anything that stored an "
    "old variant ID may stop matching, for example app mappings (print-on-demand, dropshipping), ad or marketplace feeds, "
    "review apps, or links that contain `?variant=<id>` [unverified: which of these break depends on each app; the "
    "examples come from project notes, not from Shopify]. For variants that are simply left out of the file, Shopify's "
    "docs do not say what an overwrite import does [unverified]. Before importing: keep the baseline export as a backup, "
    "keep the original option values unless the change is intended, and test-import 2-3 products on a dev store."
)


def render_report(result: Result) -> str:
    out: list[str] = []
    w = out.append
    w("# Shopify CSV Doctor report")
    w("")
    w(f"Generated by csv_doctor.py {__version__} (spec project tool). Shopify help pages checked {DOCS_CHECKED}. "
      "Row numbers are spreadsheet rows of the input file (header = row 1).")
    w("")
    w("| Item | Value |")
    w("| :--- | :--- |")
    w(f"| Input file | {code_span(result.input_name)} ({result.input_bytes:,} bytes, sha256 `{result.input_sha256[:16]}...`) |")
    w(f"| Encoding read | {md(result.encoding) or 'n/a'} |")
    tmpl_text = {
        "new": "new (current Shopify column names, e.g. URL handle, Option1 name)",
        "legacy": "legacy (older names, e.g. Handle, Option1 Name, Variant Barcode)",
        "mixed": "mixed (old and new names in one file)",
        "unknown": "unknown (no template-specific columns found)",
    }.get(result.template, result.template)
    w(f"| Header template | {tmpl_text} |")
    if not result.fatal:
        s = result.stats
        prod = s.get("products")
        w(f"| Data rows | {s.get('data_rows', 0)} ({prod if prod is not None else 'n/a'} products, "
          f"{s.get('variant_rows', 0)} variant rows, {s.get('image_rows', 0)} image-only rows) |")
    if result.baseline_name:
        w(f"| Baseline | {code_span(result.baseline_name)} |")
    for o in result.outputs:
        w(f"| Output | {code_span(o['name'])} ({o['bytes']:,} bytes, {o['rows']} rows, UTF-8 "
          f"{'with BOM' if o['bom'] else 'without BOM'}, LF line endings, sha256 `{o['sha256'][:16]}...`) |")
    if result.integrity:
        w(f"| Integrity check | {result.integrity}: the written file was re-read and matches the cleaned cells exactly |")
    w(f"| Result | {result.count(ERROR)} errors, {result.count(WARNING)} warnings, {result.count(INFO)} info, "
      f"{len(result.changes)} safe fixes. Exit code {result.exit_code} |")
    w("")

    if result.fatal:
        w("## Could not read the file")
        w("")
        w(md(result.fatal))
        w("")
        w("Nothing was written except this report.")
        w("")

    loud = loud_issues(result)
    if loud:
        w(f"## !!! VARIANT ID RISK: {len(loud)} existing variant(s) or option(s) change compared with the baseline !!!")
        w("")
        w("> **Do not import this file with \"Overwrite products with matching handles\" until you have read this.**")
        w(">")
        w("> " + LOUD_TEXT.format(date=DOCS_CHECKED))
        w("")
        w("| Row (new file) | Handle | Check | Detail |")
        w("| ---: | :--- | :--- | :--- |")
        for i in sorted_issues(loud):
            w(f"| {i.row or ''} | {code_span(i.value)} | {i.code} | {md(i.message)} |")
        w("")

    counts = Counter((i.severity, i.code) for i in result.issues)
    if counts:
        w("## Summary by check")
        w("")
        w("| Severity | Check | Count | Meaning |")
        w("| :--- | :--- | ---: | :--- |")
        for (sev, code), n in sorted(counts.items(), key=lambda x: (SEVERITY_RANK[x[0][0]], x[0][1])):
            title, meaning = CHECKS.get(code, (code, ""))
            w(f"| {sev} | {code}: {md(title)} | {n} | {md(meaning)} |")
        w("")

    for sev, heading in ((ERROR, "Errors (fix before importing)"), (WARNING, "Warnings (review before importing)"),
                         (INFO, "Info")):
        items = [i for i in result.issues if i.severity == sev and i.code not in LOUD_CODES]
        w(f"## {heading}")
        w("")
        if not items:
            w("None.")
            w("")
            continue
        w("| Row | Column | Check | Value | Detail |")
        w("| ---: | :--- | :--- | :--- | :--- |")
        for i in sorted_issues(items):
            w(f"| {i.row or ''} | {md(i.column)} | {i.code} | {code_span(i.value)} | {md(i.message)} |")
        w("")

    w("## Changes applied (safe fixes only)")
    w("")
    w("Only these fixes are ever applied: trim leading/trailing whitespace, normalize line endings to LF, write UTF-8, "
      "strip the BOM, remove fully empty rows. Quoting is rewritten in minimal CSV style; cell values are not affected. "
      "Everything else above is report-only.")
    w("")
    if not result.changes:
        w("None. The cleaned file has the same cell values as the input.")
    else:
        w("| Row | Column | Fix | Before | After |")
        w("| ---: | :--- | :--- | :--- | :--- |")
        for c in sorted(result.changes, key=lambda c: (c.row or 0, c.column or "")):
            w(f"| {c.row or ''} | {md(c.column)} | {c.code}: {md(c.description)} | {code_span(c.before)} | {code_span(c.after)} |")
    w("")

    if result.columns:
        w("## Header analysis")
        w("")
        w("| # | Column | Recognised as | Template |")
        w("| ---: | :--- | :--- | :--- |")
        for c in result.columns:
            rec = c.key or "unknown"
            if not c.exact and c.matched_as:
                rec += f" (closest: {c.matched_as})"
            w(f"| {c.index + 1} | {code_span(c.name)} | {md(rec)} | {c.template} |")
        w("")

    if len(result.outputs) > 1:
        w("## Split files")
        w("")
        w("| File | Bytes | Rows | Products | Input rows |")
        w("| :--- | ---: | ---: | ---: | :--- |")
        for o in result.outputs:
            w(f"| {code_span(o['name'])} | {o['bytes']:,} | {o['rows']} | {o['products']} | {o['first_row']}-{o['last_row']} |")
        w("")

    w("## Not checked by this tool")
    w("")
    w("- Whether Product category values exist in Shopify's Standard Product Taxonomy (format only).")
    w("- Whether image URLs are reachable, or image size limits.")
    w("- Metafield value types and references, Markets columns beyond number/boolean format.")
    w("- Multi-location stock: the product CSV quantity column only applies to single-location stores; "
      "multi-location stores use the separate inventory CSV.")
    w("- What is already in the store. Only a --baseline export shows which variants would change.")
    w("")
    w("## Sources")
    w("")
    w(f"- Shopify Help Center, Using CSV files to import and export products: {SRC_USING_CSV}")
    w(f"- Shopify Help Center, Importing products (15 MB limit, overwrite behaviour, variant IDs): {SRC_IMPORT}")
    w(f"- Shopify Help Center, Troubleshooting product CSV imports (error messages): {SRC_ISSUES}")
    w(f"- Shopify Help Center, Exporting products (sorting warning): {SRC_EXPORT}")
    w("")
    return "\n".join(out)


def result_to_json(result: Result) -> str:
    data = asdict(result)
    data.pop("rows", None)
    data.pop("columns", None)
    return json.dumps(data, ensure_ascii=False, indent=2)


def console_summary(result: Result, report_path: Path | None) -> str:
    lines = [f"CSV Doctor {__version__} - {visible(result.input_name)}"]
    if result.fatal:
        lines.append(f"FATAL: {visible(result.fatal)}")
    else:
        s = result.stats
        lines.append(f"Encoding: {result.encoding} | Template: {result.template} | {s.get('data_rows', 0)} data rows, "
                     f"{s.get('products') if s.get('products') is not None else 'n/a'} products")
    loud = loud_issues(result)
    if loud:
        bar = "!" * 72
        lines += ["", bar, f"!!  VARIANT ID RISK: {len(loud)} existing variant(s)/option(s) change vs the baseline export",
                  "!!  Do NOT import with 'Overwrite products with matching handles' before reading the report.",
                  "!!  Shopify: changing Option1/2/3 values deletes the old variant IDs and creates new ones;",
                  "!!  apps, feeds or links that use the old IDs can break. Test 2-3 products on a dev store first.",
                  bar]
        for i in sorted_issues(loud)[:10]:
            lines.append(f"  row {i.row or '-'} [{visible(i.value or '')}] {i.code}: {visible(i.message[:150])}")
        lines.append("")
    lines.append(f"Errors: {result.count(ERROR)}  Warnings: {result.count(WARNING)}  Info: {result.count(INFO)}  "
                 f"Safe fixes applied: {len(result.changes)}")
    for o in result.outputs:
        lines.append(f"Wrote {o['path']} ({o['bytes']:,} bytes, {o['rows']} rows)")
    if result.integrity:
        lines.append(f"Integrity check: {result.integrity}")
    if report_path:
        lines.append(f"Report: {report_path}")
    shown = [i for i in sorted_issues(result.issues) if i.severity == ERROR][:12]
    if shown:
        lines.append("First errors:")
        for i in shown:
            val = f" [{visible(i.value)}]" if i.value else ""
            lines.append(f"  row {i.row or '-'} {visible(i.column or '')}{val} {i.code}")
    lines.append(f"Exit code: {result.exit_code}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="csv_doctor.py",
        description="Check a Shopify product CSV for spreadsheet damage and import problems. Applies only safe fixes "
                    "(whitespace, line endings, UTF-8, BOM, empty rows) and lists every change.")
    p.add_argument("input", type=Path, help="Shopify product CSV to check")
    p.add_argument("--out", type=Path, help="write the cleaned CSV here (UTF-8, LF, original column order)")
    p.add_argument("--report", type=Path, help="write the Markdown report here")
    p.add_argument("--json", type=Path, help="also write the findings as JSON")
    p.add_argument("--baseline", type=Path, help="a fresh Shopify export of the same products, to detect variant ID risks")
    p.add_argument("--strict", action="store_true", help="exit 1 on warnings too")
    p.add_argument("--bom", action="store_true", help="write a UTF-8 BOM at the start of the cleaned file")
    p.add_argument("--split", action="store_true", help="split the cleaned file into parts without splitting a product")
    p.add_argument("--split-max-bytes", type=int, default=DEFAULT_SPLIT_MAX_BYTES,
                   help=f"maximum bytes per part with --split (default {DEFAULT_SPLIT_MAX_BYTES:,}; Shopify limit 15 MB)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def output_path_problem(args: argparse.Namespace) -> str | None:
    """Refuse output paths that would overwrite the input, the baseline backup, or each other."""
    sources = [("input file", args.input)] + ([("baseline file", args.baseline)] if args.baseline is not None else [])
    outputs = [(flag, path) for flag, path in (("--out", args.out), ("--report", args.report), ("--json", args.json))
               if path is not None]
    for flag, path in outputs:
        for label, src in sources:
            hit = would_be_written(path, src, args.split) if flag == "--out" else same_path(path, src)
            if hit:
                what = "a --split part of --out" if flag == "--out" and not same_path(path, src) else flag
                return f"{what} would overwrite the {label} ({src.name}); keep it as your backup and choose another name"
    for i, (flag_a, a) in enumerate(outputs):
        for flag_b, b in outputs[i + 1:]:
            hit = would_be_written(a, b, args.split) if flag_a == "--out" else same_path(a, b)
            if hit:
                return f"{flag_a} and {flag_b} point to the same file ({b.name}); use different names"
    return None


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.input.is_file():
        print(f"error: input file not found: {args.input}", file=sys.stderr)
        return EXIT_FATAL
    if args.baseline is not None and not args.baseline.is_file():
        print(f"error: baseline file not found: {args.baseline}", file=sys.stderr)
        return EXIT_FATAL
    problem = output_path_problem(args)
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        return EXIT_FATAL
    if args.split_max_bytes < 1024 or args.split_max_bytes > SHOPIFY_MAX_BYTES:
        print(f"error: --split-max-bytes must be between 1024 and {SHOPIFY_MAX_BYTES}", file=sys.stderr)
        return EXIT_FATAL
    try:
        result = run(args.input, args.out, args.baseline, args.bom, args.split, args.split_max_bytes, args.strict)
    except FatalInputError as exc:  # baseline unreadable
        print(f"error: baseline could not be read: {exc}", file=sys.stderr)
        return EXIT_FATAL
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FATAL
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(render_report(result), encoding="utf-8", newline="\n")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(result_to_json(result), encoding="utf-8", newline="\n")
    print(console_summary(result, args.report))
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
