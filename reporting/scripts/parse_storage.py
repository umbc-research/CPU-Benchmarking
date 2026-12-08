#!/usr/bin/env python3
"""Parse storage_fio_*.json files into daily CSVs and LaTeX summary files."""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import mean

VOLUMES = ("ceph_hdd", "ceph_nvme")

METRICS = (
    "randread_small_1t",
    "randwrite_small_1t",
    "randread_large_1t",
    "randwrite_large_1t",
    "randread_small_2t",
    "randwrite_small_2t",
    "randread_large_2t",
    "randwrite_large_2t",
    "randread_small_4t",
    "randwrite_small_4t",
    "randread_large_4t",
    "randwrite_large_4t",
)

METRIC_LABELS = [
    ("randread_large_1t", "1M Rand Read", "1t"),
    ("randread_large_2t", "1M Rand Read", "2t"),
    ("randread_large_4t", "1M Rand Read", "4t"),
    ("randwrite_large_1t", "1M Rand Write", "1t"),
    ("randwrite_large_2t", "1M Rand Write", "2t"),
    ("randwrite_large_4t", "1M Rand Write", "4t"),
    ("randread_small_1t", "4k Rand Read", "1t"),
    ("randread_small_2t", "4k Rand Read", "2t"),
    ("randread_small_4t", "4k Rand Read", "4t"),
    ("randwrite_small_1t", "4k Rand Write", "1t"),
    ("randwrite_small_2t", "4k Rand Write", "2t"),
    ("randwrite_small_4t", "4k Rand Write", "4t"),
]


def parse_iso_date(ts: str) -> date:
    cleaned = ts.strip().replace("Z", "+00:00")
    return datetime.fromisoformat(cleaned).date()


def load_records(
    input_dir: Path,
    since: date | None = None,
    until: date | None = None,
) -> list[dict]:
    records = []
    skipped = 0

    for path in sorted(input_dir.glob("storage_fio_*.json")):
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            run_date = parse_iso_date(data["timestamp"])
        except Exception as exc:
            print(f"[warn] Skipping {path.name}: {exc}")
            skipped += 1
            continue

        if since and run_date < since:
            continue
        if until and run_date > until:
            continue

        data["_run_date"] = run_date
        records.append(data)

    if skipped:
        print(f"[info] Skipped {skipped} unreadable/invalid JSON file(s).")
    return records


def build_daily_aggregates(records: list[dict]) -> dict[str, dict[date, dict[str, list[float]]]]:
    # grouped[volume][date][metric] -> list of floats
    grouped: dict[str, dict[date, dict[str, list[float]]]] = {
        vol: defaultdict(lambda: defaultdict(list)) for vol in VOLUMES
    }

    for rec in records:
        run_date: date = rec["_run_date"]
        volumes_obj = rec.get("volumes")
        if not isinstance(volumes_obj, dict):
            continue

        for vol in VOLUMES:
            vol_metrics = volumes_obj.get(vol)
            if not isinstance(vol_metrics, dict):
                continue
            for metric in METRICS:
                val = vol_metrics.get(metric)
                if isinstance(val, (int, float)):
                    grouped[vol][run_date][metric].append(float(val))

    return grouped


def date_span(start: date, end: date) -> list[date]:
    days = []
    cur = start
    while cur <= end:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def write_volume_csv(
    out_path: Path,
    vol_data: dict[date, dict[str, list[float]]],
    all_dates: list[date],
) -> None:
    fieldnames = ["date", "n_runs"] + [f"{m}_mean" for m in METRICS]

    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()

        for d in all_dates:
            day_metrics = vol_data.get(d)
            row: dict[str, str | int] = {"date": d.isoformat()}
            if not day_metrics:
                row["n_runs"] = 0
                for m in METRICS:
                    row[f"{m}_mean"] = "nan"
            else:
                row["n_runs"] = max((len(v) for v in day_metrics.values()), default=0)
                for m in METRICS:
                    vals = day_metrics.get(m)
                    row[f"{m}_mean"] = f"{mean(vals):.2f}" if vals else "nan"
            writer.writerow(row)


def write_meta_tex(
    out_path: Path,
    records: list[dict],
    start_date: date,
    end_date: date,
    active_days: int,
) -> None:
    nodes = {r.get("node") for r in records if r.get("node")}
    lines = [
        f"\\newcommand{{\\reportStartDate}}{{{start_date.isoformat()}}}",
        f"\\newcommand{{\\reportEndDate}}{{{end_date.isoformat()}}}",
        f"\\newcommand{{\\reportGeneratedDate}}{{{date.today().isoformat()}}}",
        f"\\newcommand{{\\storageRunCount}}{{{len(records)}}}",
        f"\\newcommand{{\\storageNodeCount}}{{{len(nodes)}}}",
        f"\\newcommand{{\\storageDayCount}}{{{active_days}}}",
    ]
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def fmt_vol_stats(vol_data: dict[date, dict[str, list[float]]], metric: str) -> tuple[str, str]:
    daily_means = [
        (d, mean(day_map[metric]))
        for d, day_map in vol_data.items()
        if day_map.get(metric)
    ]
    if not daily_means:
        return "--", "--"

    overall_mean = mean(val for _, val in daily_means)
    worst_day, worst_val = min(daily_means, key=lambda pair: pair[1])
    return f"{overall_mean:.2f}", f"{worst_val:.2f} ({worst_day.strftime('%m/%d')})"


def write_summary_table_tex(
    out_path: Path,
    grouped: dict[str, dict[date, dict[str, list[float]]]],
) -> None:
    rows = []
    for idx, (metric, label, threads) in enumerate(METRIC_LABELS):
        hdd_mean, hdd_worst = fmt_vol_stats(grouped["ceph_hdd"], metric)
        nvme_mean, nvme_worst = fmt_vol_stats(grouped["ceph_nvme"], metric)
        rows.append(
            f"{label} & {threads} & {hdd_mean} & {hdd_worst} & {nvme_mean} & {nvme_worst} \\\\"
        )
        if idx in (2, 5, 8):
            rows.append("\\addlinespace[4pt]")

    tex = "\n".join(
        [
            "\\begin{table}[htbp]",
            "\\centering",
            "\\small",
            "\\caption{Storage daily-mean throughput summary (MiB/s). Worst Day shows the lowest daily mean observed in the reporting window.}",
            "\\begin{tabular}{@{}llrrrr@{}}",
            "\\toprule",
            "Workload & Threads & HDD Mean & HDD Worst Day & NVMe Mean & NVMe Worst Day \\\\",
            "\\midrule",
            *rows,
            "\\bottomrule",
            "\\end{tabular}",
            "\\end{table}",
            "",
        ]
    )
    out_path.write_text(tex, encoding="utf-8")


def run_parse(
    input_dir: Path,
    data_dir: Path,
    days: int | None = None,
    since_str: str | None = None,
    until_str: str | None = None,
) -> dict:
    until = date.fromisoformat(until_str) if until_str else None
    since = date.fromisoformat(since_str) if since_str else None

    if days is not None:
        anchor = until or date.today()
        since = anchor - timedelta(days=days - 1)

    records = load_records(input_dir, since=since, until=until)
    if not records:
        raise RuntimeError(f"No matching storage_fio_*.json files found in {input_dir}")

    all_run_dates = sorted({r["_run_date"] for r in records})
    start_date, end_date = all_run_dates[0], all_run_dates[-1]
    calendar_dates = date_span(start_date, end_date)
    grouped = build_daily_aggregates(records)

    data_dir.mkdir(parents=True, exist_ok=True)
    for vol in VOLUMES:
        write_volume_csv(data_dir / f"storage_daily_{vol}.csv", grouped[vol], calendar_dates)

    write_meta_tex(
        data_dir / "storage_meta.tex",
        records=records,
        start_date=start_date,
        end_date=end_date,
        active_days=len(all_run_dates),
    )
    write_summary_table_tex(data_dir / "storage_summary_table.tex", grouped)

    print(
        f"[ok] Parsed {len(records)} runs across {len(all_run_dates)} active days "
        f"({start_date} to {end_date}) -> {data_dir}"
    )
    return {"start_date": start_date, "end_date": end_date, "runs": len(records)}


def main() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    reporting_dir = Path(__file__).resolve().parents[1]

    parser = argparse.ArgumentParser(description="Aggregate storage FIO JSONs to daily CSVs.")
    parser.add_argument("--input-dir", type=Path, default=repo_root / "output")
    parser.add_argument("--data-dir", type=Path, default=reporting_dir / "build" / "data")
    parser.add_argument("--days", type=int, default=None, help="Include last N days")
    parser.add_argument("--since", type=str, default=None, help="Start date YYYY-MM-DD")
    parser.add_argument("--until", type=str, default=None, help="End date YYYY-MM-DD")
    args = parser.parse_args()

    run_parse(
        input_dir=args.input_dir,
        data_dir=args.data_dir,
        days=args.days,
        since_str=args.since,
        until_str=args.until,
    )


if __name__ == "__main__":
    main()
