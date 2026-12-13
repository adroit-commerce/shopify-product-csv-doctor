#!/usr/bin/env python3
"""Generate the synthetic sample CSVs in ../samples (deterministic output).

All brands, products, SKUs, URLs and barcodes are made up for testing.
Barcodes are computed with the GS1 check digit so the tool's checks have
something real to test against; most use the 200-299 prefix range that GS1
reserves for in-store use, but any of them could still collide with a real
number by chance. Do not use them on real products.

Usage: python tools/make_samples.py [target_dir]
"""
from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from csv_doctor import gtin_check_digit  # noqa: E402

VENDOR = "Adroit Demo Supply"
IMG = "https://example.com/images"

NEW_COLS = [
    ("Title", "title"), ("URL handle", "handle"), ("Description", "body"), ("Vendor", "vendor"),
    ("Product category", "product_category"), ("Type", "type"), ("Tags", "tags"),
    ("Published on online store", "published"), ("Status", "status"), ("SKU", "sku"), ("Barcodes", "barcode"),
    ("Option1 name", "option1_name"), ("Option1 value", "option1_value"),
    ("Option2 name", "option2_name"), ("Option2 value", "option2_value"),
    ("Price", "price"), ("Compare-at price", "compare_at_price"), ("Charge tax", "taxable"),
    ("Inventory tracker", "inventory_tracker"), ("Inventory quantity", "inventory_qty"),
    ("Continue selling when out of stock", "inventory_policy"), ("Weight value (grams)", "grams"),
    ("Weight unit for display", "weight_unit"), ("Requires shipping", "requires_shipping"),
    ("Fulfillment service", "fulfillment_service"), ("Product image URL", "image_src"),
    ("Image position", "image_position"), ("Image alt text", "image_alt"), ("Gift card", "gift_card"),
    ("SEO title", "seo_title"), ("SEO description", "seo_description"),
]

LEGACY_COLS = [
    ("Handle", "handle"), ("Title", "title"), ("Body (HTML)", "body"), ("Vendor", "vendor"),
    ("Product Category", "product_category"), ("Type", "type"), ("Tags", "tags"), ("Published", "published"),
    ("Option1 Name", "option1_name"), ("Option1 Value", "option1_value"),
    ("Option2 Name", "option2_name"), ("Option2 Value", "option2_value"),
    ("Variant SKU", "sku"), ("Variant Grams", "grams"), ("Variant Inventory Tracker", "inventory_tracker"),
    ("Variant Inventory Qty", "inventory_qty"), ("Variant Inventory Policy", "inventory_policy"),
    ("Variant Fulfillment Service", "fulfillment_service"), ("Variant Price", "price"),
    ("Variant Compare At Price", "compare_at_price"), ("Variant Requires Shipping", "requires_shipping"),
    ("Variant Taxable", "taxable"), ("Variant Barcode", "barcode"), ("Image Src", "image_src"),
    ("Image Position", "image_position"), ("Image Alt Text", "image_alt"), ("Gift Card", "gift_card"),
    ("SEO Title", "seo_title"), ("SEO Description", "seo_description"),
    ("Variant Weight Unit", "weight_unit"), ("Status", "status"),
]


def ean13(n: int) -> str:
    """EAN-13 in the 200 prefix range with a correct check digit."""
    body = f"200{n:09d}"
    return body + str(gtin_check_digit(body))


def upc12(body11: str) -> str:
    return body11 + str(gtin_check_digit(body11))


def bad_check(code: str) -> str:
    """Same code with a deliberately wrong check digit."""
    return code[:-1] + str((int(code[-1]) + 1) % 10)


def to_csv(header: list[str], rows: list[list[str]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue()


def table(cols: list[tuple[str, str]], dict_rows: list[dict]) -> str:
    return to_csv([c for c, _ in cols], [[r.get(k, "") for _, k in cols] for r in dict_rows])


def variant(handle: str, opts: list[tuple[str, str]], sku: str, barcode: str, price: str, qty: str,
            grams: str = "900", repeat_names: bool = True) -> dict:
    r = {"handle": handle, "sku": sku, "barcode": barcode, "price": price, "taxable": "true",
         "inventory_tracker": "shopify", "inventory_qty": qty, "inventory_policy": "deny", "grams": grams,
         "weight_unit": "kg", "requires_shipping": "true", "fulfillment_service": "manual"}
    for i, (name, value) in enumerate(opts, start=1):
        if repeat_names:
            r[f"option{i}_name"] = name
        r[f"option{i}_value"] = value
    return r


def product_fields(title: str, body: str, ptype: str, tags: str, category: str = "") -> dict:
    return {"title": title, "body": body, "vendor": VENDOR, "product_category": category, "type": ptype,
            "tags": tags, "published": "false", "status": "draft", "gift_card": "false",
            "seo_title": title, "seo_description": f"{title} by {VENDOR} (synthetic sample)."}


def image(handle: str, name: str, pos: int, alt: str) -> dict:
    return {"handle": handle, "image_src": f"{IMG}/{name}", "image_position": str(pos), "image_alt": alt}


def clean_catalog(repeat_names: bool) -> list[dict]:
    rows: list[dict] = []
    # 1. Linen sheet set: two options, taxonomy breadcrumb (example from Shopify's CSV guide)
    h = "linen-sheet-set"
    combos = [("Queen", "Natural", "89.00"), ("Queen", "Slate", "89.00"), ("King", "Natural", "109.00"),
              ("King", "Slate", "109.00")]
    for i, (size, color, price) in enumerate(combos):
        r = variant(h, [("Size", size), ("Color", color)], f"LSS-{size[0]}-{color[:3].upper()}", ean13(1001 + i),
                    price, str(12 - i), "1400", repeat_names or i == 0)
        if i == 0:
            r.update(product_fields(
                "Linen Sheet Set",
                "<p>Stonewashed linen sheet set, sample product.</p>\n<p>Includes a fitted sheet, a flat sheet and "
                "two \"envelope\" pillowcases.</p>",
                "Bedding", "linen, bedroom, sample",
                "Home & Garden > Linens & Bedding > Bedding > Bed Sheets"))
            r.update({"image_src": f"{IMG}/linen-sheet-set-natural.jpg", "image_position": "1",
                      "image_alt": "Linen sheet set in natural"})
        rows.append(r)
    rows.append(image(h, "linen-sheet-set-slate.jpg", 2, "Linen sheet set in slate"))

    # 2. Percale sheet set: one option, taxonomy ID (example from Shopify's CSV guide)
    h = "percale-sheet-set"
    for i, (size, price) in enumerate([("Queen", "59.00"), ("King", "69.00")]):
        r = variant(h, [("Size", size)], f"PSS-{size[0]}", ean13(2001 + i), price, "8", "1100", repeat_names or i == 0)
        if i == 0:
            r.update(product_fields("Percale Sheet Set", "<p>Crisp cotton percale, sample product.</p>", "Bedding",
                                    "cotton, bedroom, sample", "hg-15-1-2"))
            r.update({"image_src": f"{IMG}/percale-sheet-set.jpg", "image_position": "1",
                      "image_alt": "Percale sheet set"})
        rows.append(r)

    # 3. Canvas tote: single variant, two extra image rows
    h = "canvas-tote"
    r = variant(h, [("Title", "Default Title")], "CT-001", ean13(3001), "24.00", "30", "300", True)
    r.update(product_fields("Canvas Tote", "<p>Heavy canvas tote, sample product. Holds 15 L.</p>", "Bags",
                            "bags, sample"))
    r.update({"image_src": f"{IMG}/canvas-tote-front.jpg", "image_position": "1", "image_alt": "Tote, front"})
    r["compare_at_price"] = "29.00"
    rows.append(r)
    rows.append(image(h, "canvas-tote-side.jpg", 2, "Tote, side"))
    rows.append(image(h, "canvas-tote-inside.jpg", 3, "Tote, inside pocket"))

    # 4. Enamel mug: single variant, non-ASCII text
    h = "enamel-mug"
    r = variant(h, [("Title", "Default Title")], "EM-001", upc12("01234567890"), "14.50", "40", "350", True)
    r.update(product_fields("Enamel Mug", "<p>Café-style enamel mug, 350 ml. Sample product.</p>", "Kitchen",
                            "kitchen, sample"))
    r.update({"image_src": f"{IMG}/enamel-mug.jpg", "image_position": "1", "image_alt": "Enamel mug"})
    rows.append(r)
    return rows


def practice_import() -> str:
    """Three small draft products for a test import on a dev store.

    Image columns are left out on purpose: Shopify downloads image URLs during import and the
    example.com placeholders used in the other samples would fail.
    """
    rows = []
    for r in clean_catalog(repeat_names=True):
        if r.get("image_src") and not r.get("sku"):
            continue  # image-only row
        if r["handle"] == "enamel-mug":
            continue
        r = dict(r)
        for k in ("image_src", "image_position", "image_alt"):
            r.pop(k, None)
        r["handle"] = "adroit-practice-" + r["handle"]
        if r.get("title"):
            r["title"] = "Practice " + r["title"]
            r["seo_title"] = r["title"]
        rows.append(r)
    cols = [c for c in NEW_COLS if c[1] not in ("image_src", "image_position", "image_alt")]
    return table(cols, rows)


def excel_damaged() -> str:
    rows: list[dict] = []
    h = "trail-sock"
    socks = [
        # (size as Excel left it, color, sku, barcode)
        ("11-Sep", "Charcoal", "TS-CHA-911", "8.90123E+11"),      # size 9-11 became a date; barcode in sci notation
        ("12-Oct", "Charcoal", "TS-CHA-1012", "12345678905"),     # size 10-12 became a date; UPC lost its leading 0
        ("11-Sep", "Moss", "1.00235E+11", ean13(4003)),           # SKU in sci notation
        ("12-Oct", "Moss", "100236.0", bad_check(ean13(4004))),   # SKU got ".0"; barcode check digit wrong
    ]
    for i, (size, color, sku, bc) in enumerate(socks):
        r = variant(h, [("Size", size), ("Color", color)], sku, bc, "16.00", "25", "80")
        r["requires_shipping"] = "TRUE"
        r["taxable"] = "TRUE"
        if i == 0:
            r.update(product_fields("Trail Sock", "<p>Merino blend trail sock, sample product.</p>", "Socks",
                                    "socks, sample"))
            r["published"] = "FALSE"
            r["image_src"] = f"{IMG}/trail-sock.jpg"
            r["image_position"] = "1"
        rows.append(r)

    h = "kids-rain-boot"
    for i, (size, sku, bc) in enumerate([("1-Mar", "004810", upc12("04000000101")),
                                         ("2-Mar", "004811", upc12("04000000102")),
                                         ("3-Mar", "4812", upc12("04000000103").lstrip("0"))]):  # lost zeros
        r = variant(h, [("Size", size)], sku, bc, "32.00", "6", "500")
        if i == 0:
            r.update(product_fields("Kids Rain Boot", "<p>Rubber rain boot, sample product. Sizes were typed as "
                                    "3/1, 3/2, 3/3 in the supplier sheet.</p>", "Shoes", "kids, sample"))
            r["image_src"] = f"{IMG}/kids-rain-boot.jpg"
            r["image_position"] = "1"
        rows.append(r)
    return table(NEW_COLS, rows)


def duplicate_variants() -> str:
    rows: list[dict] = []
    h = "field-jacket"
    jacket = [("Olive", "M", "FJ-OLV-M"), ("Olive", "L", "FJ-OLV-L"), ("Olive", "M", "FJ-OLV-M2"),
              ("Sand", "M", "FJ-SND-M")]
    for i, (color, size, sku) in enumerate(jacket):
        r = variant(h, [("Color", color), ("Size", size)], sku, ean13(5001 + i), "120.00", "5", "1200")
        if i == 0:
            r.update(product_fields("Field Jacket", "<p>Waxed cotton jacket, sample product.</p>", "Outerwear",
                                    "jackets, sample"))
        rows.append(r)
    # another product interrupts the jacket rows (as after sorting in a spreadsheet)
    r = variant("camp-mug", [("Title", "Default Title")], "CM-001", ean13(6001), "12.00", "50", "300")
    r.update(product_fields("Camp Mug", "<p>Steel camp mug, sample product.</p>", "Kitchen", "sample"))
    rows.append(r)
    # jacket continues: case-only duplicate and inconsistent option name
    r = variant(h, [("Colour", "Sand"), ("Size", "m")], "FJ-SND-M2", ean13(5005), "120.00", "5", "1200")
    rows.append(r)
    # variant row that lost its handle
    r = variant("", [("Color", "Sand"), ("Size", "L")], "FJ-SND-L", ean13(5006), "120.00", "5", "1200")
    rows.append(r)
    # same handle as camp-mug but a different product
    r = variant("camp-mug", [("Title", "Default Title")], "CM-002", ean13(6002), "15.00", "20", "450")
    r.update(product_fields("Camp Mug XL", "<p>Larger steel mug, sample product.</p>", "Kitchen", "sample"))
    rows.append(r)
    # first row of a product without a title, handle with spaces
    r = variant("rain shell", [("Size", "M")], "RS-M", ean13(7001), "95.00", "4", "600")
    rows.append(r)
    r = variant("rain shell", [("Size", "L")], "RS-L", ean13(7002), "95.00", "4", "600")
    r.update(product_fields("Rain Shell", "<p>Packable shell, sample product.</p>", "Outerwear", "sample"))
    rows.append(r)
    return table(NEW_COLS, rows)


def mixed_headers() -> str:
    header = ["Handle", "Title", "Description", "Vendor", "Category", "Product category", "Type", "Status",
              "Option1 Name", "Option1 value", "Variant SKU", "Barcode", "Barcodes", "Variant Price",
              "Compare-at price", "URL Handle", "Colour Family"]
    rows = [
        ["wool-throw", "Wool Throw", "<p>Wool throw, sample product.</p>", VENDOR,
         "Home & Garden > Linens & Bedding > Bedding", "Throws", "Home & Garden > Linens & Bedding", "draft",
         "Color", "Oat", "WT-OAT", ean13(8001), ean13(8001), "79.00", "", "wool-throw", "Neutral"],
        ["wool-throw", "", "", "", "", "", "", "", "Color", "Rust", "WT-RST", ean13(8002), ean13(8002), "79.00", "",
         "wool-throw", "Warm"],
    ]
    return to_csv(header, rows)


def cp1252_bytes() -> bytes:
    rows = []
    r = variant("cafe-au-lait-mug", [("Title", "Default Title")], "CLM-001", ean13(9001), "18.00", "15", "400")
    r.update(product_fields("Café au Lait Mug",
                            "<p>Hand-glazed – the ‘barista’ favourite. Naïve flower print. €18 retail.</p>",
                            "Kitchen", "kitchen, sample"))
    rows.append(r)
    text = table(NEW_COLS, rows)
    return text.encode("cp1252")


def baseline_and_changed() -> tuple[str, str]:
    def tee(rows_spec, opt1_name="Color"):
        out = []
        for i, (color, size, sku, bc) in enumerate(rows_spec):
            r = variant("harbor-tee", [(opt1_name, color), ("Size", size)], sku, bc, "28.00", "10", "200")
            if i == 0:
                r.update(product_fields("Harbor Tee", "<p>Midweight cotton tee, sample product.</p>", "T-Shirts",
                                        "tees, sample"))
                r["image_src"] = f"{IMG}/harbor-tee.jpg"
                r["image_position"] = "1"
            out.append(r)
        return out

    def tote():
        r = variant("canvas-tote", [("Title", "Default Title")], "CT-001", ean13(3001), "24.00", "30", "300")
        r.update(product_fields("Canvas Tote", "<p>Heavy canvas tote, sample product.</p>", "Bags", "sample"))
        return [r]

    def simple(handle, title, sku, n):
        r = variant(handle, [("Title", "Default Title")], sku, ean13(n), "19.00", "10", "100")
        r.update(product_fields(title, f"<p>{title}, sample product.</p>", "Accessories", "sample"))
        return [r]

    base = (tee([("Navy", "S", "HT-NAV-S", ean13(10001)), ("Navy", "M", "HT-NAV-M", ean13(10002)),
                 ("Sand", "S", "HT-SND-S", ean13(10003)), ("Sand", "M", "HT-SND-M", ean13(10004))])
            + tote() + simple("old-scarf", "Old Scarf", "OS-001", 10101))
    changed = (tee([("Midnight", "S", "HT-NAV-S", ean13(10001)), ("Midnight", "M", "HT-NAV-M", ean13(10002)),
                    ("Sand", "M", "HT-SND-M", ean13(10004)), ("Sand", "L", "HT-SND-L", ean13(10005))],
                   opt1_name="Colour")
               + tote() + simple("field-cap", "Field Cap", "FC-001", 10201))
    return table(NEW_COLS, base), table(NEW_COLS, changed)


def messy_bytes() -> bytes:
    header = ["Title ", "URL handle", "Description", "Vendor", "Product category", "Tags", "Published on online store",
              "Status", "Option1 name", "Option1 value", "SKU", "Barcodes", "Price", "Compare-at price",
              "Inventory tracker", "Inventory quantity", "Continue selling when out of stock",
              "Weight unit for display", "Product image URL", "Image position"]
    E = [""] * len(header)

    def row(**kw):
        r = list(E)
        for k, v in kw.items():
            r[KEYS[k]] = v
        return r

    KEYS = {"title": 0, "handle": 1, "body": 2, "vendor": 3, "pc": 4, "tags": 5, "pub": 6, "status": 7, "o1n": 8,
            "o1v": 9, "sku": 10, "bc": 11, "price": 12, "cap": 13, "tracker": 14, "qty": 15, "policy": 16,
            "unit": 17, "img": 18, "pos": 19}
    rows = [
        row(title="CafÃ© Mug ", handle=" cafe-mug", body="<p>Donâ€™t microwave.</p>\r\n<p>Sample product.</p>",
            vendor=VENDOR, pc="Mugs", tags="“Limited”", pub="yes", status="Active", o1n="Size ",
            o1v="Small ", sku="CM-S", bc=ean13(11001), price="$19.99", cap="24.00", tracker="shopify", qty="-3",
            policy="Deny", unit="kgs", img="https://example.com/images/cafe-mug.jpg", pos="1"),
        row(handle="cafe-mug", o1n="Size", o1v="Large", sku="CM-L", bc=ean13(11002), price="19,99",
            tracker="shopify", qty="4.5", policy="backorder", unit="kg"),
        list(E),
        row(handle="cafe-mug", img="www.example.com/images/cafe-mug-side.jpg", pos="2"),
        row(handle="cafe-mug", img="https://example.com/images/cafe-mug-top.jpg", pos="3"),
        row(title="Stoneware Bowl", handle="stoneware-bowl", vendor=VENDOR, status="draft", pub="false",
            o1n="Title", o1v="Default Title", sku="SB-001", bc=ean13(11003), price="1,299.00", cap="-5.00",
            tracker="shopify", qty="7", policy="deny", unit="kg"),
    ]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    w.writerow(header)
    for r in rows:
        w.writerow(r)
    text = buf.getvalue() + "\r\n"  # trailing blank line
    return b"\xef\xbb\xbf" + text.encode("utf-8")


def build_samples(target: Path) -> list[Path]:
    target.mkdir(parents=True, exist_ok=True)
    files: dict[str, bytes] = {
        "clean_products.csv": table(NEW_COLS, clean_catalog(repeat_names=True)).encode("utf-8"),
        "clean_products_legacy.csv": table(LEGACY_COLS, clean_catalog(repeat_names=False)).encode("utf-8"),
        "practice_import_3_products.csv": practice_import().encode("utf-8"),
        "excel_damaged.csv": excel_damaged().encode("utf-8"),
        "duplicate_variants.csv": duplicate_variants().encode("utf-8"),
        "mixed_headers.csv": mixed_headers().encode("utf-8"),
        "cp1252_products.csv": cp1252_bytes(),
        "messy_formatting.csv": messy_bytes(),
    }
    base, changed = baseline_and_changed()
    files["baseline_export.csv"] = base.encode("utf-8")
    files["changed_for_reimport.csv"] = changed.encode("utf-8")
    written = []
    for name, data in files.items():
        p = target / name
        p.write_bytes(data)
        written.append(p)
    return written


if __name__ == "__main__":
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "samples"
    for path in build_samples(dest):
        print(f"wrote {path} ({path.stat().st_size} bytes)")
