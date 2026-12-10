#!/usr/bin/env python3
"""Parse benchmark JSONs, compile LaTeX report, and archive the PDF."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

from parse_storage import run_parse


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
    parser.add_argument("--days", type=int, default=None, help="Include last N days")
    parser.add_argument("--since", type=str, default=None, help="Start date YYYY-MM-DD")
    parser.add_argument("--until", type=str, default=None, help="End date YYYY-MM-DD")
    parser.add_argument("--output-name", type=str, default=None, help="Override archived PDF filename")
    parser.add_argument("--skip-compile", action="store_true", help="Only generate CSVs/TeX data")
    args = parser.parse_args()

    meta = run_parse(
        input_dir=args.input_dir,
        data_dir=data_dir,
        days=args.days,
        since_str=args.since,
        until_str=args.until,
    )

    if args.skip_compile:
        print("[ok] --skip-compile set; stopping after data generation.")
        return

    pdf_path = compile_latex(reporting_dir, build_dir)

    archive_dir.mkdir(parents=True, exist_ok=True)
    out_name = args.output_name or f"cluster_report_{date.today().isoformat()}.pdf"
    archived_pdf = archive_dir / out_name
    shutil.copy2(pdf_path, archived_pdf)
    print(f"[ok] Report archived: {archived_pdf} (window: {meta['start_date']} to {meta['end_date']})")


if __name__ == "__main__":
    main()
