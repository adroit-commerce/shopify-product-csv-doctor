#!/usr/bin/env python3
"""Run csv_doctor.py on every sample and store the outputs in ../examples.

Usage: python tools/build_examples.py [target_dir]

Reports name files without directories, so the output is the same on every
machine. Console transcripts (*.console.txt) are written only when the target
is the project's own examples/ folder.
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import csv_doctor  # noqa: E402

# (sample stem, extra arguments)
RUNS: list[tuple[str, list[str]]] = [
    ("clean_products", []),
    ("clean_products_legacy", []),
    ("excel_damaged", []),
    ("duplicate_variants", []),
    ("mixed_headers", []),
    ("cp1252_products", []),
    ("messy_formatting", []),
    ("changed_for_reimport", ["--baseline", "samples/baseline_export.csv"]),
]


def _rel(path: Path) -> str:
    try:
        return os.path.relpath(path, ROOT).replace("\\", "/")
    except ValueError:  # different drive on Windows
        return str(path)


def build_examples(target: Path) -> dict[str, int]:
    target = target.resolve()
    target.mkdir(parents=True, exist_ok=True)
    own_folder = target == (ROOT / "examples").resolve()
    codes: dict[str, int] = {}
    old_cwd = os.getcwd()
    os.chdir(ROOT)
    try:
        jobs = [(stem, extra, target / f"{stem}.cleaned.csv", target / f"{stem}.report.md") for stem, extra in RUNS]
        split_dir = target / "split"
        split_dir.mkdir(exist_ok=True)
        jobs.append(("clean_products", ["--split", "--split-max-bytes", "1500"],
                     split_dir / "clean_products.csv", split_dir / "clean_products.report.md"))
        for stem, extra, out, report in jobs:
            argv = [f"samples/{stem}.csv", "--out", _rel(out), "--report", _rel(report), *extra]
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = csv_doctor.main(argv)
            key = f"{stem}{'+split' if '--split' in extra else ''}"
            codes[key] = code
            if own_folder:
                transcript = f"$ python csv_doctor.py {' '.join(argv)}\n{buf.getvalue()}"
                report.with_name(report.name.replace(".report.md", ".console.txt")).write_text(
                    transcript, encoding="utf-8", newline="\n")
    finally:
        os.chdir(old_cwd)
    return codes


if __name__ == "__main__":
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "examples"
    for name, code in build_examples(dest).items():
        print(f"{name}: exit code {code}")
