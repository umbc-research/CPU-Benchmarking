#!/usr/bin/env python3
"""Parse benchmark JSONs, compile LaTeX report, and archive the PDF."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import parse_cpu
import parse_memory
import parse_network
import parse_storage

# Parsers run in report order; each exposes run_parse(input_dir, data_dir, days, since_str, until_str)
PARSERS = (parse_cpu, parse_memory, parse_network, parse_storage)

DEFAULT_WINDOW_MONTHS = 3


def subtract_months(anchor: date, months: int) -> date:
    """Return `anchor` shifted back by `months` calendar months (day clamped to month end)."""
    year = anchor.year + (anchor.month - 1 - months) // 12
    month = (anchor.month - 1 - months) % 12 + 1
    next_month_start = date(year + (month == 12), month % 12 + 1, 1)
    last_day = (next_month_start - date.resolution).day
    return date(year, month, min(anchor.day, last_day))


def compile_latex(reporting_dir: Path, build_dir: Path) -> Path:
    latexmk = shutil.which("latexmk")
    pdflatex = shutil.which("pdflatex")

    if latexmk and shutil.which("perl"):
        cmds = [
            [
                latexmk,
                "-pdf",
                "-interaction=nonstopmode",
                "-halt-on-error",
                f"-output-directory={build_dir.name}",
                "tex/main.tex",
            ]
        ]
    elif pdflatex:
        base_cmd = [
            pdflatex,
            "-interaction=nonstopmode",
            "-halt-on-error",
            f"-output-directory={build_dir.name}",
            "tex/main.tex",
        ]
        # Two passes resolve shared pgfplots legend references
        cmds = [base_cmd, base_cmd]
    else:
        raise RuntimeError(
            "Neither latexmk nor pdflatex found in PATH. "
            "Run on a compute node with: module load texLive/2026"
        )

    for cmd in cmds:
        print(f"[run] {' '.join(cmd)}")
        proc = subprocess.run(cmd, cwd=reporting_dir, capture_output=True, text=True)
        if proc.returncode != 0:
            print(proc.stdout[-3000:])
            print(proc.stderr[-1500:], file=sys.stderr)
            raise RuntimeError(f"LaTeX compilation failed (exit {proc.returncode}).")

    pdf_path = build_dir / "main.pdf"
    if not pdf_path.exists():
        raise RuntimeError(f"Expected PDF not found at {pdf_path}")
    return pdf_path


def main() -> None:
    reporting_dir = Path(__file__).resolve().parents[1]
    repo_root = reporting_dir.parent
    build_dir = reporting_dir / "build"
    data_dir = build_dir / "data"
    archive_dir = reporting_dir / "archive"

    parser = argparse.ArgumentParser(description="Build cluster benchmark PDF report.")
    parser.add_argument("--input-dir", type=Path, default=repo_root / "output")
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help=f"Include last N days (default window: last {DEFAULT_WINDOW_MONTHS} months)",
    )
    parser.add_argument(
        "--since",
        type=str,
        default=None,
        help=f"Start date YYYY-MM-DD (default: {DEFAULT_WINDOW_MONTHS} months before --until/today)",
    )
    parser.add_argument("--until", type=str, default=None, help="End date YYYY-MM-DD")
    parser.add_argument("--output-name", type=str, default=None, help="Override archived PDF filename")
    parser.add_argument("--skip-compile", action="store_true", help="Only generate CSVs/TeX data")
    args = parser.parse_args()

    since_str = args.since
    if args.days is None and since_str is None:
        anchor = date.fromisoformat(args.until) if args.until else date.today()
        since_str = subtract_months(anchor, DEFAULT_WINDOW_MONTHS).isoformat()
        print(f"[info] No window specified; defaulting to last {DEFAULT_WINDOW_MONTHS} months (since {since_str}).")

    metas = [
        mod.run_parse(
            input_dir=args.input_dir,
            data_dir=data_dir,
            days=args.days,
            since_str=since_str,
            until_str=args.until,
        )
        for mod in PARSERS
    ]
    window_start = min(m["start_date"] for m in metas)
    window_end = max(m["end_date"] for m in metas)

    if args.skip_compile:
        print("[ok] --skip-compile set; stopping after data generation.")
        return

    pdf_path = compile_latex(reporting_dir, build_dir)

    archive_dir.mkdir(parents=True, exist_ok=True)
    out_name = args.output_name or f"cluster_report_{date.today().isoformat()}.pdf"
    archived_pdf = archive_dir / out_name
    shutil.copy2(pdf_path, archived_pdf)
    print(f"[ok] Report archived: {archived_pdf} (window: {window_start} to {window_end})")


if __name__ == "__main__":
    main()
