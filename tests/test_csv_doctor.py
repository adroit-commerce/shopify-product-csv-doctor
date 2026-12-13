"""Tests for csv_doctor.py (standard library unittest only).

Run from the project folder:
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import csv_doctor as cd  # noqa: E402
from build_examples import build_examples  # noqa: E402
from make_samples import build_samples  # noqa: E402

SAMPLES = ROOT / "samples"
EXAMPLES = ROOT / "examples"
SCRIPT = ROOT / "csv_doctor.py"


def read_rows(path: Path) -> list[list[str]]:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return list(csv.reader(io.StringIO(raw.decode("utf-8"), newline="")))


def cli(*args: str | Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", cwd=ROOT)


def issues(result: cd.Result, code: str) -> list[cd.Issue]:
    return [i for i in result.issues if i.code == code]


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, name: str, text: str | bytes) -> Path:
        p = self.tmp / name
        p.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return p


# ---------------------------------------------------------------------------


class TestHelpers(unittest.TestCase):
    def test_gtin_check_digit(self):
        self.assertEqual(cd.gtin_check_digit("01234567890"), 5)
        self.assertTrue(cd.gtin_is_valid("012345678905"))
        self.assertTrue(cd.gtin_is_valid("4006381333931"))
        self.assertFalse(cd.gtin_is_valid("4006381333932"))
        # leading zeros never change the check digit, which is why zero-padding can be tested
        self.assertTrue(cd.gtin_is_valid("12345678905"))

    def test_describe_sci_counts_lost_digits(self):
        text = cd.describe_sci("8.90123E+11")
        self.assertIn("12 digits", text)
        self.assertIn("only 6 survive", text)

    def test_looks_like_date(self):
        for v in ("1-Mar", "12-Oct", "Oct-12", "2026-03-01", "3/1/2026", "1-Mar-26"):
            self.assertTrue(cd.looks_like_date(v), v)
        for v in ("M", "3/1", "10-12", "Queen", "May"):
            self.assertFalse(cd.looks_like_date(v), v)

    def test_repair_mojibake(self):
        self.assertEqual(cd.repair_mojibake("CafÃ© Mug"), "Café Mug")
        self.assertIsNone(cd.repair_mojibake("Café Mug"))
        self.assertIsNone(cd.repair_mojibake("plain text"))


class TestCleanFiles(TempDirCase):
    def test_clean_new_template_has_no_findings(self):
        r = cd.run(SAMPLES / "clean_products.csv", self.tmp / "out.csv")
        self.assertEqual(r.template, "new")
        self.assertEqual(r.count(cd.ERROR), 0, r.issues)
        self.assertEqual(r.count(cd.WARNING), 0, r.issues)
        self.assertEqual(r.codes(cd.INFO), {"IMAGE_ROW"})
        self.assertEqual(r.changes, [])
        self.assertEqual(r.exit_code, 0)
        self.assertEqual(r.stats["products"], 4)

    def test_clean_file_round_trip_is_byte_identical(self):
        for name in ("clean_products.csv", "clean_products_legacy.csv"):
            out = self.tmp / f"out-{name}"
            r = cd.run(SAMPLES / name, out)
            self.assertEqual(r.integrity, "passed")
            self.assertEqual(out.read_bytes(), (SAMPLES / name).read_bytes(), name)
            self.assertEqual(read_rows(out), read_rows(SAMPLES / name))

    def test_practice_file_is_clean_and_has_no_image_urls(self):
        r = cd.run(SAMPLES / "practice_import_3_products.csv")
        self.assertEqual(r.count(cd.ERROR) + r.count(cd.WARNING), 0, r.issues)
        self.assertEqual(r.stats["products"], 3)
        text = (SAMPLES / "practice_import_3_products.csv").read_text(encoding="utf-8")
        self.assertNotIn("example.com", text)
        self.assertNotIn("image", text.splitlines()[0].lower())

    def test_header_only_file_warns(self):
        p = self.write("h.csv", "Title,URL handle\n")
        r = cd.run(p, self.tmp / "o.csv")
        self.assertIn("NO_DATA_ROWS", r.codes(cd.WARNING))
        self.assertEqual((self.tmp / "o.csv").read_bytes(), b"Title,URL handle\n")

    def test_legacy_template_detected(self):
        r = cd.run(SAMPLES / "clean_products_legacy.csv")
        self.assertEqual(r.template, "legacy")
        self.assertEqual(r.count(cd.ERROR) + r.count(cd.WARNING), 0, r.issues)

    def test_column_order_preserved(self):
        out = self.tmp / "out.csv"
        cd.run(SAMPLES / "mixed_headers.csv", out)
        self.assertEqual(read_rows(out)[0], read_rows(SAMPLES / "mixed_headers.csv")[0])


class TestExcelCorruption(TempDirCase):
    @classmethod
    def setUpClass(cls):
        cls.r = cd.run(SAMPLES / "excel_damaged.csv")

    def test_scientific_notation_barcode_is_error_and_unrecoverable(self):
        found = [i for i in issues(self.r, "SCI_NOTATION_ID") if i.column == "Barcodes"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].severity, cd.ERROR)
        self.assertEqual(found[0].row, 2)
        self.assertIn("will not guess", found[0].message)

    def test_scientific_notation_sku_is_error(self):
        found = [i for i in issues(self.r, "SCI_NOTATION_ID") if i.column == "SKU"]
        self.assertEqual([(i.row, i.value) for i in found], [(4, "1.00235E+11")])

    def test_no_digits_invented_in_output(self):
        out = self.tmp / "out.csv"
        cd.run(SAMPLES / "excel_damaged.csv", out)
        rows = read_rows(out)
        bc = rows[0].index("Barcodes")
        sku = rows[0].index("SKU")
        self.assertEqual(rows[1][bc], "8.90123E+11")
        self.assertEqual(rows[2][bc], "12345678905")
        self.assertEqual(rows[3][sku], "1.00235E+11")
        self.assertEqual(out.read_bytes(), (SAMPLES / "excel_damaged.csv").read_bytes())

    def test_lost_leading_zero_flagged_as_likely(self):
        found = issues(self.r, "LEADING_ZERO_LOST")
        self.assertEqual(sorted((i.row, i.value) for i in found), [(3, "12345678905"), (8, "40000001034")])
        self.assertTrue(all(i.severity == cd.WARNING for i in found))
        self.assertIn("012345678905", found[0].message + found[1].message)

    def test_float_suffix_and_check_digit(self):
        self.assertEqual([(i.row, i.value) for i in issues(self.r, "FLOAT_SUFFIX_ID")], [(5, "100236.0")])
        self.assertEqual([i.row for i in issues(self.r, "GTIN_CHECK_DIGIT")], [5])

    def test_sku_leading_zero_suspect(self):
        self.assertEqual([(i.row, i.value) for i in issues(self.r, "SKU_LEADING_ZERO_SUSPECT")], [(8, "4812")])

    def test_dates_from_sizes_flagged(self):
        values = sorted(i.value for i in issues(self.r, "DATE_CONVERTED"))
        self.assertIn("1-Mar", values)
        self.assertIn("11-Sep", values)
        self.assertIn("12-Oct", values)
        self.assertTrue(all(i.severity == cd.WARNING for i in issues(self.r, "DATE_CONVERTED")))

    def test_documented_multi_barcode_cell_is_accepted(self):
        # Format from Shopify's CSV guide: semicolon separated, optional type prefix, internal codes allowed
        p = self.write("bc.csv", "Title,URL handle,Option1 name,Option1 value,Barcodes\n"
                                 "Mug,mug,Title,Default Title,gtin:00012345678905; upc:012345678905; INTERNAL-123\n")
        r = cd.run(p)
        self.assertEqual(r.count(cd.ERROR) + r.count(cd.WARNING), 0, r.issues)

    def test_alphanumeric_sku_with_e_is_not_scientific(self):
        p = self.write("sku.csv", "Title,URL handle,SKU,Option1 name,Option1 value\nShoe,shoe,12E4,Size,9\n")
        self.assertNotIn("SCI_NOTATION_ID", cd.run(p).codes())

    def test_uppercase_booleans_are_info(self):
        self.assertTrue(issues(self.r, "BOOLEAN_CASE"))
        self.assertTrue(all(i.severity == cd.INFO for i in issues(self.r, "BOOLEAN_CASE")))


class TestDuplicatesAndHandles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = cd.run(SAMPLES / "duplicate_variants.csv")

    def test_duplicate_variant_error_lists_rows(self):
        found = issues(self.r, "DUPLICATE_VARIANT")
        msgs = {i.value: i.message for i in found}
        self.assertEqual(set(msgs), {"field-jacket", "camp-mug"})
        self.assertIn("rows 2, 4", msgs["field-jacket"])
        self.assertIn("rows 6, 9", msgs["camp-mug"])
        self.assertTrue(all(i.severity == cd.ERROR for i in found))

    def test_case_only_duplicate_warning(self):
        found = issues(self.r, "DUPLICATE_VARIANT_CASE")
        self.assertEqual(len(found), 1)
        self.assertIn("rows 5, 7", found[0].message)

    def test_inconsistent_option_names(self):
        found = issues(self.r, "OPTION_NAME_INCONSISTENT")
        self.assertEqual(len(found), 1)
        self.assertIn("'Colour'", found[0].message)

    def test_empty_handle_on_variant_row(self):
        self.assertEqual([i.row for i in issues(self.r, "EMPTY_HANDLE")], [8])

    def test_handle_rules(self):
        self.assertEqual([i.row for i in issues(self.r, "HANDLE_HAS_SPACES")], [10, 11])
        self.assertEqual([i.row for i in issues(self.r, "FIRST_ROW_NO_TITLE")], [10])
        self.assertEqual([i.value for i in issues(self.r, "HANDLE_TITLE_CONFLICT")], ["camp-mug"])
        self.assertEqual(sorted(i.value for i in issues(self.r, "HANDLE_NOT_CONTIGUOUS")), ["camp-mug", "field-jacket"])

    def test_exit_code_is_one(self):
        self.assertEqual(self.r.exit_code, 1)


class TestHeaders(TempDirCase):
    def test_mixed_template_and_header_problems(self):
        r = cd.run(SAMPLES / "mixed_headers.csv")
        self.assertEqual(r.template, "mixed")
        self.assertIn("HEADER_TEMPLATE_MIXED", r.codes(cd.WARNING))
        self.assertIn("HEADER_BARCODE_AND_BARCODES", r.codes(cd.ERROR))
        dup = issues(r, "HEADER_DUPLICATE_FIELD")
        self.assertEqual(dup[0].column, "Handle, URL Handle")
        self.assertEqual([i.column for i in issues(r, "HEADER_UNKNOWN")], ["Colour Family"])
        self.assertEqual([i.column for i in issues(r, "HEADER_CASE_MISMATCH")], ["URL Handle"])

    def test_category_versus_product_category(self):
        r = cd.run(SAMPLES / "mixed_headers.csv")
        for code in ("CATEGORY_AS_COLLECTION", "CATEGORY_AND_PRODUCT_CATEGORY", "TYPE_LOOKS_LIKE_TAXONOMY",
                     "PRODUCT_CATEGORY_FORMAT"):
            self.assertIn(code, r.codes(cd.WARNING), code)
        self.assertIn("Collection", issues(r, "CATEGORY_AS_COLLECTION")[0].message)

    def test_category_and_collection_both_present(self):
        p = self.write("cc.csv", "Title,URL handle,Category,Collection\nMug,mug,Kitchen,Kitchen\n")
        r = cd.run(p)
        self.assertIn("CATEGORY_AND_COLLECTION", r.codes(cd.WARNING))

    def test_valid_taxonomy_values_pass(self):
        r = cd.run(SAMPLES / "clean_products.csv")
        self.assertNotIn("PRODUCT_CATEGORY_FORMAT", r.codes())

    def test_required_columns_missing(self):
        p = self.write("nt.csv", "URL handle,Price\nmug,10.00\n")
        r = cd.run(p)
        self.assertIn("REQUIRED_COLUMN_MISSING", r.codes(cd.ERROR))

    def test_no_handle_column_with_untitled_rows_is_error(self):
        p = self.write("nh.csv", "Title,Option1 name,Option1 value,Price\nMug,Size,S,10.00\n,Size,L,12.00\n")
        r = cd.run(p)
        errs = [i for i in issues(r, "REQUIRED_COLUMN_MISSING") if i.severity == cd.ERROR]
        self.assertEqual([i.row for i in errs], [3])

    def test_option_columns_missing_warning(self):
        p = self.write("no.csv", "Title,URL handle,SKU,Price\nMug,mug,M-1,10.00\n")
        r = cd.run(p)
        self.assertIn("OPTION_COLUMNS_MISSING", r.codes(cd.WARNING))

    def test_semicolon_file_detected(self):
        p = self.write("semi.csv", "Title;URL handle;Price\nMug;mug;10,00\n")
        r = cd.run(p)
        self.assertIn("DELIMITER_NOT_COMMA", r.codes(cd.ERROR))

    def test_ragged_row(self):
        p = self.write("rag.csv", "Title,URL handle,Price\nMug,mug,10.00,extra\n")
        r = cd.run(p, self.tmp / "out.csv")
        self.assertEqual([i.row for i in issues(r, "RAGGED_ROW")], [2])
        self.assertEqual(read_rows(self.tmp / "out.csv")[1], ["Mug", "mug", "10.00", "extra"])


class TestFormattingAndSafeFixes(TempDirCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmpdir.name) / "messy.out.csv"
        cls.r = cd.run(SAMPLES / "messy_formatting.csv", cls.out)

    @classmethod
    def tearDownClass(cls):
        cls.tmpdir.cleanup()

    def test_bom_stripped_and_lf_written(self):
        data = self.out.read_bytes()
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", data)
        codes = {c.code for c in self.r.changes}
        self.assertTrue({"BOM_STRIPPED", "LINE_ENDINGS", "CELL_LINE_ENDINGS"} <= codes)

    def test_whitespace_trimmed_and_listed_per_cell(self):
        trims = {(c.row, c.column, c.before, c.after) for c in self.r.changes if c.code == "TRIM_WHITESPACE"}
        self.assertIn((2, "Option1 value", "Small ", "Small"), trims)
        self.assertIn((2, "URL handle", " cafe-mug", "cafe-mug"), trims)
        self.assertIn((1, "Title", "Title ", "Title"),
                      {(c.row, c.column, c.before, c.after) for c in self.r.changes if c.code == "HEADER_TRIM"})

    def test_fully_empty_rows_removed_and_listed(self):
        removed = [c.row for c in self.r.changes if c.code == "EMPTY_ROW_REMOVED"]
        self.assertEqual(removed, [4, 8])
        self.assertEqual(len(read_rows(self.out)), 1 + 5)

    def test_every_change_is_listed(self):
        """Original cells + listed changes must give exactly the output: nothing changes silently."""
        raw = (SAMPLES / "messy_formatting.csv").read_bytes()[3:].decode("utf-8")
        original = list(csv.reader(io.StringIO(raw, newline="")))
        header = [h.strip() if any(c.code == "HEADER_TRIM" and c.before == h for c in self.r.changes) else h
                  for h in original[0]]
        rows = {n: list(cells) for n, cells in enumerate(original[1:], start=2)}
        for c in self.r.changes:
            if c.code == "EMPTY_ROW_REMOVED":
                del rows[c.row]
            elif c.code in ("TRIM_WHITESPACE", "CELL_LINE_ENDINGS"):
                rows[c.row][header.index(c.column)] = c.after
        expected = [header] + [rows[n] for n in sorted(rows)]
        self.assertEqual(read_rows(self.out), expected)

    def test_prices(self):
        self.assertEqual(sorted(i.value for i in issues(self.r, "PRICE_NOT_NUMERIC")), ["$19.99", "1,299.00", "19,99"])
        self.assertEqual([i.value for i in issues(self.r, "PRICE_NEGATIVE")], ["-5.00"])

    def test_inventory(self):
        self.assertEqual([(i.severity, i.value) for i in issues(self.r, "INVENTORY_NEGATIVE")], [(cd.WARNING, "-3")])
        self.assertEqual([(i.severity, i.value) for i in issues(self.r, "INVENTORY_NOT_INTEGER")], [(cd.ERROR, "4.5")])
        pol = {i.value: i.severity for i in issues(self.r, "INVENTORY_POLICY_INVALID")}
        self.assertEqual(pol, {"Deny": cd.WARNING, "backorder": cd.ERROR})

    def test_text_quality(self):
        moji = issues(self.r, "MOJIBAKE")
        self.assertEqual({i.column for i in moji}, {"Title", "Description"})
        self.assertIn("Café Mug", moji[0].message + moji[1].message)
        self.assertEqual([i.column for i in issues(self.r, "SMART_QUOTES")], ["Tags"])

    def test_images_and_values(self):
        self.assertIn("2 row(s)", issues(self.r, "IMAGE_ROW")[0].message)
        self.assertEqual([i.row for i in issues(self.r, "IMAGE_URL_INVALID")], [5])
        self.assertEqual([i.value for i in issues(self.r, "BOOLEAN_INVALID")], ["yes"])
        self.assertEqual([i.value for i in issues(self.r, "WEIGHT_UNIT_INVALID")], ["kgs"])
        self.assertEqual([(i.severity, i.value) for i in issues(self.r, "STATUS_INVALID")], [(cd.INFO, "Active")])

    def test_mojibake_is_not_auto_fixed(self):
        rows = read_rows(self.out)
        self.assertEqual(rows[1][0], "CafÃ© Mug")


class TestEncoding(TempDirCase):
    def test_cp1252_fallback_warns_and_writes_utf8(self):
        out = self.tmp / "out.csv"
        r = cd.run(SAMPLES / "cp1252_products.csv", out)
        self.assertEqual(r.encoding, "cp1252 (fallback)")
        self.assertEqual(r.codes(cd.WARNING), {"ENCODING_FALLBACK"})
        text = out.read_bytes().decode("utf-8")
        for s in ("Café au Lait Mug", "‘barista’", "–", "€18", "Naïve"):
            self.assertIn(s, text)
        reenc = {c.column for c in r.changes if c.code == "REENCODED"}
        self.assertEqual(reenc, {"Title", "Description", "SEO title", "SEO description"})

    def test_utf16_input(self):
        p = self.write("u16.csv", "Title,URL handle\nMug,mug\n".encode("utf-16"))
        out = self.tmp / "out.csv"
        r = cd.run(p, out)
        self.assertIn("ENCODING_UTF16", r.codes(cd.WARNING))
        self.assertEqual(out.read_bytes(), b"Title,URL handle\nMug,mug\n")

    def test_bom_option(self):
        out = self.tmp / "out.csv"
        r = cd.run(SAMPLES / "clean_products.csv", out, bom=True)
        self.assertTrue(out.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertEqual(r.integrity, "passed")
        self.assertEqual(out.read_bytes()[3:], (SAMPLES / "clean_products.csv").read_bytes())


class TestBaseline(TempDirCase):
    def test_option_change_is_loud(self):
        r = cd.run(SAMPLES / "changed_for_reimport.csv", baseline=SAMPLES / "baseline_export.csv")
        changed = issues(r, "BASELINE_OPTION_VALUES_CHANGED")
        self.assertEqual(sorted(i.row for i in changed), [2, 3])
        self.assertIn("'Navy / S'", " ".join(i.message for i in changed))
        self.assertEqual(len(issues(r, "BASELINE_VARIANT_MISSING")), 1)
        self.assertIn("Sand / S", issues(r, "BASELINE_VARIANT_MISSING")[0].message)
        self.assertEqual(len(issues(r, "BASELINE_OPTION_NAME_CHANGED")), 1)
        self.assertEqual([i.value for i in issues(r, "BASELINE_NEW_PRODUCT")], ["field-cap"])
        self.assertEqual([i.value for i in issues(r, "BASELINE_PRODUCT_NOT_IN_FILE")], ["old-scarf"])
        self.assertEqual(len(issues(r, "BASELINE_NEW_VARIANT")), 1)
        self.assertEqual(r.exit_code, 1)
        report = cd.render_report(r)
        self.assertIn("VARIANT ID RISK", report)
        self.assertIn("deletes the existing variant IDs", report)
        self.assertIn("[unverified]", report)

    def test_cli_prints_loud_banner(self):
        p = cli(SAMPLES / "changed_for_reimport.csv", "--baseline", SAMPLES / "baseline_export.csv")
        self.assertEqual(p.returncode, 1)
        self.assertIn("!!  VARIANT ID RISK", p.stdout)
        self.assertIn("!" * 72, p.stdout)

    def test_unchanged_file_has_no_risk(self):
        r = cd.run(SAMPLES / "baseline_export.csv", baseline=SAMPLES / "baseline_export.csv")
        self.assertFalse(r.codes() & cd.LOUD_CODES)
        self.assertEqual(r.exit_code, 0)

    def test_legacy_baseline_matches_new_template(self):
        r = cd.run(SAMPLES / "clean_products.csv", baseline=SAMPLES / "clean_products_legacy.csv")
        self.assertFalse(r.codes() & cd.LOUD_CODES, r.issues)

    def test_option_columns_removed(self):
        p = self.write("noopt.csv", "Title,URL handle,SKU,Price\nHarbor Tee,harbor-tee,HT-NAV-S,28.00\n")
        r = cd.run(p, baseline=SAMPLES / "baseline_export.csv")
        self.assertIn("BASELINE_OPTION_COLUMNS_REMOVED", r.codes(cd.WARNING))

    def test_unreadable_baseline_is_error(self):
        b = self.write("empty.csv", b"")
        r = cd.run(SAMPLES / "clean_products.csv", baseline=b)
        self.assertIn("BASELINE_UNREADABLE", r.codes(cd.ERROR))


class TestSizeLimitAndSplit(TempDirCase):
    """Builds a >15 MB CSV at runtime in a temp folder (nothing large is committed)."""

    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.big = Path(cls.tmpdir.name) / "big.csv"
        body = "<p>" + ("Synthetic filler text for size testing. " * 80) + "</p>"
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["Title", "URL handle", "Description", "Option1 name", "Option1 value", "SKU", "Price"])
        n = 0
        while buf.tell() <= cd.SHOPIFY_MAX_BYTES + 500_000:
            h = f"bulk-product-{n:05d}"
            w.writerow([f"Bulk Product {n}", h, body, "Size", "S", f"BP{n:05d}-S", "10.00"])
            w.writerow(["", h, "", "Size", "M", f"BP{n:05d}-M", "10.00"])
            w.writerow(["", h, "", "Size", "L", f"BP{n:05d}-L", "12.00"])
            n += 1
        cls.big.write_bytes(buf.getvalue().encode("utf-8"))
        cls.products = n

    @classmethod
    def tearDownClass(cls):
        cls.tmpdir.cleanup()

    def test_over_limit_is_error_with_exit_code_1(self):
        self.assertGreater(self.big.stat().st_size, cd.SHOPIFY_MAX_BYTES)
        report = self.tmp / "r.md"
        p = cli(self.big, "--out", self.tmp / "out.csv", "--report", report)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("FILE_TOO_LARGE", report.read_text(encoding="utf-8"))

    def test_split_keeps_products_whole(self):
        out = self.tmp / "out.csv"
        p = cli(self.big, "--out", out, "--split")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        parts = sorted(self.tmp.glob("out.part*.csv"))
        self.assertGreaterEqual(len(parts), 2)
        self.assertFalse(out.exists())
        seen: dict[str, Path] = {}
        all_rows: list[list[str]] = []
        for part in parts:
            self.assertLessEqual(part.stat().st_size, cd.DEFAULT_SPLIT_MAX_BYTES)
            rows = read_rows(part)
            self.assertEqual(rows[0][0], "Title")
            self.assertTrue(rows[1][0], f"{part.name} must start with a product's first row")
            for r in rows[1:]:
                self.assertIs(seen.setdefault(r[1], part), part, f"{r[1]} is split across files")
            all_rows.extend(rows[1:])
        self.assertEqual(all_rows, read_rows(self.big)[1:])
        self.assertEqual(len(seen), self.products)

    def test_split_refuses_when_rows_not_contiguous(self):
        r = cd.run(SAMPLES / "duplicate_variants.csv", self.tmp / "o.csv", split=True, split_max=1024)
        self.assertIn("SPLIT_NOT_CONTIGUOUS", r.codes(cd.ERROR))
        self.assertTrue((self.tmp / "o.csv").exists())

    def test_split_group_too_large(self):
        p = self.write("one.csv", "Title,URL handle,Description\nBig,big," + "x" * 3000 + "\n")
        r = cd.run(p, self.tmp / "o.csv", split=True, split_max=1024)
        self.assertIn("SPLIT_GROUP_TOO_LARGE", r.codes(cd.ERROR))

    def test_small_file_split_not_needed(self):
        r = cd.run(SAMPLES / "clean_products.csv", self.tmp / "o.csv", split=True)
        self.assertIn("SPLIT_NOT_NEEDED", r.codes(cd.INFO))
        self.assertEqual(len(r.outputs), 1)


class TestCli(TempDirCase):
    def test_clean_exit_zero_and_files_written(self):
        out, rep, js = self.tmp / "o.csv", self.tmp / "r.md", self.tmp / "r.json"
        p = cli(SAMPLES / "clean_products.csv", "--out", out, "--report", rep, "--json", js)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(out.exists() and rep.exists())
        data = json.loads(js.read_text(encoding="utf-8"))
        self.assertEqual(data["exit_code"], 0)
        self.assertIn("Integrity check: passed", p.stdout)

    def test_errors_exit_one(self):
        self.assertEqual(cli(SAMPLES / "excel_damaged.csv").returncode, 1)

    def test_strict_turns_warnings_into_failure(self):
        self.assertEqual(cli(SAMPLES / "cp1252_products.csv").returncode, 0)
        self.assertEqual(cli(SAMPLES / "cp1252_products.csv", "--strict").returncode, 1)

    def test_missing_input_exit_two(self):
        self.assertEqual(cli(self.tmp / "nope.csv").returncode, 2)

    def test_bad_arguments_exit_two(self):
        self.assertEqual(cli().returncode, 2)
        self.assertEqual(cli(SAMPLES / "clean_products.csv", "--split-max-bytes", "10").returncode, 2)

    def test_refuses_to_overwrite_input(self):
        p = self.write("in.csv", (SAMPLES / "clean_products.csv").read_bytes())
        self.assertEqual(cli(p, "--out", p).returncode, 2)

    def test_broken_quoting_exit_two_with_report(self):
        p = self.write("bad.csv", 'Title,URL handle,Description\nMug,mug,"unclosed quote\n')
        rep = self.tmp / "r.md"
        res = cli(p, "--out", self.tmp / "o.csv", "--report", rep)
        self.assertEqual(res.returncode, 2)
        self.assertIn("Could not read the file", rep.read_text(encoding="utf-8"))
        self.assertFalse((self.tmp / "o.csv").exists())

    def test_empty_file_exit_two(self):
        self.assertEqual(cli(self.write("e.csv", b"")).returncode, 2)


def outside_code_spans(line: str) -> str:
    """Remove Markdown code spans (any fence length) so the rest can be checked for raw HTML/links."""
    return re.sub(r"(`+)(?!`).*?(?<!`)\1(?!`)", "", line)


class TestReviewRegressions(TempDirCase):
    """Bugs found in the adversarial review. Each test failed before the fix."""

    # --- headers -------------------------------------------------------------------------------------------
    def test_market_columns_in_a_new_export_are_not_mixed(self):
        # using-csv, Markets section: exports name market columns "Included / [Market]", "Price / [Market]",
        # "Compare At Price / [Market]".
        p = self.write("m.csv", "Title,URL handle,Option1 name,Option1 value,SKU,Price,Price / United States,"
                                "Compare At Price / United States,Included / United States,Compare-at price / International\n"
                                "Mug,mug,Title,Default Title,M1,10.00,12.00,,true,\n")
        r = cd.run(p)
        self.assertEqual(r.template, "new")
        self.assertNotIn("HEADER_TEMPLATE_MIXED", r.codes())
        self.assertNotIn("HEADER_UNKNOWN", r.codes())

    def test_escaped_semicolon_in_barcodes_is_not_split(self):
        self.assertEqual(cd.split_barcodes(r"ABC\;123; gtin:00012345678905;;"), [r"ABC\;123", "gtin:00012345678905"])
        p = self.write("b.csv", "Title,URL handle,Option1 name,Option1 value,Barcodes\n"
                                "Mug,mug,Title,Default Title,ABC\\;123; gtin:00012345678905\n")
        r = cd.run(p)
        self.assertNotIn("GTIN_LENGTH", r.codes(), r.issues)

    def test_unicode_letters_in_handle_are_letters(self):
        p = self.write("h.csv", "Title,URL handle\nMug,café-mug\nCup,cup_1\n")
        self.assertEqual([i.value for i in issues(cd.run(p), "HANDLE_UNUSUAL_CHARS")], ["cup_1"])

    def test_option_columns_missing_cites_variant_deletion(self):
        p = self.write("no.csv", "Title,URL handle,SKU,Price\nMug,mug,M-1,10.00\n")
        msg = issues(cd.run(p), "OPTION_COLUMNS_MISSING")[0].message
        self.assertIn("existing variants are deleted", msg)

    # --- Excel damage ----------------------------------------------------------------------------------------
    def test_excel_15_digit_precision_loss(self):
        p = self.write("p.csv", "Title,URL handle,Option1 name,Option1 value,SKU\n"
                                "Mug,mug,Title,Default Title,12345678901234500000\n")
        found = issues(cd.run(p), "EXCEL_PRECISION_LOST")
        self.assertEqual([(i.row, i.value) for i in found], [(2, "12345678901234500000")])
        p2 = self.write("p2.csv", "Title,URL handle,Option1 name,Option1 value,SKU\n"
                                  "Mug,mug,Title,Default Title,12345678901234567\n")
        self.assertNotIn("EXCEL_PRECISION_LOST", cd.run(p2).codes())

    def test_excel_cell_length_limit(self):
        p = self.write("t.csv", "Title,URL handle,Description\nMug,mug," + "a" * 32767 + "\n")
        self.assertIn("EXCEL_CELL_LIMIT", cd.run(p).codes(cd.WARNING))
        p2 = self.write("t2.csv", "Title,URL handle,Description\nMug,mug," + "a" * 32766 + "\n")
        self.assertNotIn("EXCEL_CELL_LIMIT", cd.run(p2).codes())

    # --- encoding / wrong file type ------------------------------------------------------------------------
    def test_xlsx_renamed_to_csv_is_fatal(self):
        p = self.write("x.csv", b"PK\x03\x04\x14\x00\x06\x00\x08\x00[Content_Types].xml\x00\x00")
        out = self.tmp / "o.csv"
        r = cd.run(p, out)
        self.assertEqual(r.exit_code, 2)
        self.assertIn("xlsx", r.fatal)
        self.assertFalse(out.exists())

    def test_utf16_without_bom_is_decoded(self):
        p = self.write("u.csv", "Title,URL handle\nCafé Mug,mug\n".encode("utf-16-le"))
        out = self.tmp / "o.csv"
        r = cd.run(p, out)
        self.assertEqual(r.encoding, "utf-16-le (no BOM)")
        self.assertIn("ENCODING_UTF16", r.codes(cd.WARNING))
        self.assertEqual(out.read_bytes(), "Title,URL handle\nCafé Mug,mug\n".encode("utf-8"))

    def test_binary_file_with_nul_bytes_is_fatal(self):
        p = self.write("bin.csv", b"Title,URL handle\nMug,m\x00ug\n")
        r = cd.run(p)
        self.assertEqual(r.exit_code, 2)
        self.assertIn("NUL", r.fatal)

    # --- baseline ------------------------------------------------------------------------------------------
    def test_sku_swapped_between_existing_variants_is_reported(self):
        head = "Title,URL handle,Option1 name,Option1 value,SKU,Price\n"
        base = self.write("base.csv", head + "Tee,tee,Size,S,T-S,10.00\n,tee,Size,M,T-M,10.00\n")
        new = self.write("new.csv", head + "Tee,tee,Size,S,T-M,10.00\n,tee,Size,M,T-S,10.00\n")
        r = cd.run(new, baseline=base)
        found = issues(r, "BASELINE_SKU_MOVED")
        self.assertEqual(sorted(i.row for i in found), [2, 3])
        self.assertIn("[unverified", found[0].message)
        self.assertEqual(r.exit_code, 0)  # a warning, not a variant ID risk
        self.assertEqual(cd.run(new, baseline=base, strict=True).exit_code, 1)
        # unchanged file: no SKU_MOVED
        self.assertNotIn("BASELINE_SKU_MOVED", cd.run(base, baseline=base).codes())

    def test_option_columns_removed_is_loud_and_cites_docs(self):
        p = self.write("noopt.csv", "Title,URL handle,SKU,Price\nHarbor Tee,harbor-tee,HT-NAV-S,28.00\n")
        r = cd.run(p, baseline=SAMPLES / "baseline_export.csv")
        self.assertIn("existing variants are deleted", issues(r, "BASELINE_OPTION_COLUMNS_REMOVED")[0].message)
        self.assertEqual(r.exit_code, 1)

    # --- report and console safety -------------------------------------------------------------------------
    def test_backticks_in_a_value_cannot_close_the_code_span(self):
        p = self.write("bt.csv", "Title,URL handle,Option1 name,Option1 value,Price\n"
                                 "Mug,mug,Title,Default Title,x``<img src=x onerror=alert(1)>``\n")
        report = cd.render_report(cd.run(p))
        lines = [ln for ln in report.splitlines() if "onerror" in ln]
        self.assertTrue(lines)
        for ln in lines:
            self.assertNotIn("<img", outside_code_spans(ln), ln)

    def test_html_and_links_from_csv_are_escaped_in_report(self):
        p = self.write("h.csv", "Title,URL handle,<img src=x onerror=alert(1)>,Option1 name,Option1 value\n"
                                "<script>alert(1)</script>,mug,a,Size,S\n"
                                "[click](javascript:alert(1)),mug,b,Size,M\n")
        report = cd.render_report(cd.run(p))
        for ln in report.splitlines():
            rest = outside_code_spans(ln)
            self.assertIsNone(re.search(r"(?<!\\)<[A-Za-z/]", rest), ln)
            self.assertNotIn("](javascript", rest.replace("\\]", ""), ln)

    def test_console_does_not_pass_terminal_escape_codes(self):
        p = self.write("esc.csv", "Title,URL handle,Price\nMug,mug,\x1b[31mRED\n")
        res = cli(p)
        self.assertNotIn("\x1b", res.stdout)
        self.assertIn("\\u001b[31mRED", res.stdout)

    # --- never overwrite the input, the baseline backup, or another output --------------------------------
    def _copy(self, name: str, sample: str = "clean_products.csv") -> Path:
        return self.write(name, (SAMPLES / sample).read_bytes())

    def test_report_or_json_cannot_overwrite_input(self):
        p = self._copy("in.csv")
        before = p.read_bytes()
        for flag in ("--report", "--json"):
            res = cli(p, flag, p)
            self.assertEqual(res.returncode, 2, flag)
            self.assertIn("overwrite the input file", res.stderr)
            self.assertEqual(p.read_bytes(), before, flag)

    def test_out_cannot_overwrite_baseline_backup(self):
        p = self._copy("in.csv")
        base = self._copy("backup.csv", "messy_formatting.csv")
        before = base.read_bytes()
        for flag in ("--out", "--report", "--json"):
            res = cli(p, "--baseline", base, flag, base)
            self.assertEqual(res.returncode, 2, flag)
            self.assertIn("baseline file", res.stderr)
            self.assertEqual(base.read_bytes(), before, flag)

    def test_outputs_must_be_different_files(self):
        p = self._copy("in.csv")
        res = cli(p, "--out", self.tmp / "o.csv", "--report", self.tmp / "o.csv")
        self.assertEqual(res.returncode, 2)
        self.assertFalse((self.tmp / "o.csv").exists())

    def test_split_part_cannot_overwrite_input(self):
        p = self._copy("cleaned.part01.csv")
        before = p.read_bytes()
        res = cli(p, "--out", self.tmp / "cleaned.csv", "--split", "--split-max-bytes", "1500")
        self.assertEqual(res.returncode, 2)
        self.assertEqual(p.read_bytes(), before)
        # the library call is guarded too
        r = cd.run(p, self.tmp / "cleaned.csv", split=True, split_max=1500)
        self.assertIn("OUTPUT_COLLISION", r.codes(cd.ERROR))
        self.assertEqual(p.read_bytes(), before)
        self.assertEqual(r.outputs, [])

    def test_run_refuses_out_equal_to_input(self):
        p = self._copy("in.csv", "messy_formatting.csv")
        before = p.read_bytes()
        r = cd.run(p, p)
        self.assertIn("OUTPUT_COLLISION", r.codes(cd.ERROR))
        self.assertEqual(p.read_bytes(), before)

    @unittest.skipUnless(os.name == "nt", "case-insensitive file names are a Windows behaviour")
    def test_out_with_different_case_is_still_the_input_on_windows(self):
        p = self._copy("in.csv")
        self.assertEqual(cli(p, "--out", self.tmp / "IN.CSV").returncode, 2)

    # --- split ---------------------------------------------------------------------------------------------
    def test_split_without_handle_column_treats_each_row_as_a_product(self):
        p = self.write("nh.csv", "Title,Description\n" + "".join(f"P{i},{'x' * 400}\n" for i in range(10)))
        r = cd.run(p, self.tmp / "o.csv", split=True, split_max=1500)
        self.assertNotIn("SPLIT_GROUP_TOO_LARGE", r.codes())
        self.assertGreater(len(r.outputs), 1)
        rows = [row for o in r.outputs for row in read_rows(Path(o["path"]))[1:]]
        self.assertEqual(rows, read_rows(p)[1:])

    def test_old_part_files_from_an_earlier_run_are_reported(self):
        out = self.tmp / "o.csv"
        first = cd.run(SAMPLES / "clean_products.csv", out, split=True, split_max=1500)
        self.assertEqual(len(first.outputs), 3)
        self.assertNotIn("OLD_OUTPUT_FILES", first.codes())
        second = cd.run(SAMPLES / "clean_products.csv", out)
        old = issues(second, "OLD_OUTPUT_FILES")
        self.assertEqual(len(old), 1)
        self.assertIn("o.part01.csv", old[0].message)
        third = cd.run(SAMPLES / "clean_products.csv", out, split=True, split_max=1500)
        self.assertIn("o.csv", issues(third, "OLD_OUTPUT_FILES")[0].message)
        self.assertTrue((self.tmp / "o.part03.csv").exists())  # reported, never deleted


class TestReproducibility(TempDirCase):
    def test_committed_samples_match_generator(self):
        for path in build_samples(self.tmp / "samples"):
            self.assertEqual(path.read_bytes(), (SAMPLES / path.name).read_bytes(), path.name)

    def test_committed_examples_match_current_code(self):
        build_examples(self.tmp / "ex")
        produced = sorted(p for p in (self.tmp / "ex").rglob("*") if p.suffix in (".csv", ".md"))
        self.assertGreaterEqual(len(produced), 18)
        for p in produced:
            committed = EXAMPLES / p.relative_to(self.tmp / "ex")
            self.assertTrue(committed.exists(), committed)
            self.assertEqual(p.read_bytes(), committed.read_bytes(), str(committed))

    def test_docs_match_the_code(self):
        total = unittest.TestLoader().discover(str(ROOT / "tests"), top_level_dir=str(ROOT / "tests")).countTestCases()
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for claim in (f"Ran {total} tests", f"{total} tests, 0 failures, 0 errors", f"{total} unittest tests"):
            self.assertTrue(claim in readme, f"README.md should say '{claim}' (test count is stale)")


if __name__ == "__main__":
    unittest.main()
