#!/usr/bin/env python3
"""Parse network_omb_*.json files into a daily CSV and LaTeX summary files."""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import mean

# Interconnect is uniform across partitions, so results are aggregated cluster-wide.
# Latency: lower is better. Bandwidth: higher is better.
METRICS = ("latency_us", "peak_bandwidth_gbps")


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

    for path in sorted(input_dir.glob("network_omb_*.json")):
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


def build_daily_aggregates(records: list[dict]) -> dict[date, dict[str, list[float]]]:
    # grouped[date][metric] -> list of floats (null/missing values are ignored)
    grouped: dict[date, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))

    for rec in records:
        run_date: date = rec["_run_date"]
        for metric in METRICS:
            val = rec.get(metric)
            if isinstance(val, (int, float)):
                grouped[run_date][metric].append(float(val))

    return grouped


def date_span(start: date, end: date) -> list[date]:
    days = []
    cur = start
    while cur <= end:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def write_daily_csv(
    out_path: Path,
    daily_data: dict[date, dict[str, list[float]]],
    all_dates: list[date],
) -> None:
    fieldnames = ["date", "n_runs"] + [f"{m}_mean" for m in METRICS]

    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()

        for d in all_dates:
            day_metrics = daily_data.get(d)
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
    lines = [
        f"\\newcommand{{\\networkRunCount}}{{{len(records)}}}",
        f"\\newcommand{{\\networkDayCount}}{{{active_days}}}",
    ]
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def fmt_stats(
    daily_data: dict[date, dict[str, list[float]]],
    metric: str,
    lower_is_better: bool,
) -> tuple[str, str, str]:
    daily_means = [
        (d, mean(day_map[metric]))
        for d, day_map in daily_data.items()
        if day_map.get(metric)
    ]
    if not daily_means:
        return "--", "--", "--"

    overall_mean = mean(val for _, val in daily_means)
    pick_best, pick_worst = (min, max) if lower_is_better else (max, min)
    best_day, best_val = pick_best(daily_means, key=lambda pair: pair[1])
    worst_day, worst_val = pick_worst(daily_means, key=lambda pair: pair[1])
    return (
        f"{overall_mean:.2f}",
        f"{best_val:.2f} ({best_day.strftime('%m/%d')})",
        f"{worst_val:.2f} ({worst_day.strftime('%m/%d')})",
    )


def write_summary_table_tex(
    out_path: Path,
    daily_data: dict[date, dict[str, list[float]]],
) -> None:
    lat_mean, lat_best, lat_worst = fmt_stats(daily_data, "latency_us", lower_is_better=True)
    bw_mean, bw_best, bw_worst = fmt_stats(daily_data, "peak_bandwidth_gbps", lower_is_better=False)

    tex = "\n".join(
        [
            "\\begin{table}[htbp]",
            "\\centering",
            "\\small",
            "\\caption{Network (OSU) daily-mean summary across all tested node pairs. Best/Worst Day show the best/worst daily mean observed in the reporting window.}",
            "\\begin{tabular}{@{}lrrr@{}}",
            "\\toprule",
            "Metric & Mean & Best Day & Worst Day \\\\",
            "\\midrule",
            f"Latency ($\\mu$s) & {lat_mean} & {lat_best} & {lat_worst} \\\\",
            f"Peak Bandwidth (Gbps) & {bw_mean} & {bw_best} & {bw_worst} \\\\",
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
        raise RuntimeError(f"No matching network_omb_*.json files found in {input_dir}")

    all_run_dates = sorted({r["_run_date"] for r in records})
    start_date, end_date = all_run_dates[0], all_run_dates[-1]
    calendar_dates = date_span(start_date, end_date)
    daily_data = build_daily_aggregates(records)

    data_dir.mkdir(parents=True, exist_ok=True)
    write_daily_csv(data_dir / "network_daily.csv", daily_data, calendar_dates)

    write_meta_tex(
        data_dir / "network_meta.tex",
        records=records,
        start_date=start_date,
        end_date=end_date,
        active_days=len(all_run_dates),
    )
    write_summary_table_tex(data_dir / "network_summary_table.tex", daily_data)

    print(
        f"[ok] Parsed {len(records)} network runs across {len(all_run_dates)} active days "
        f"({start_date} to {end_date}) -> {data_dir}"
    )
    return {"start_date": start_date, "end_date": end_date, "runs": len(records)}


def main() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    reporting_dir = Path(__file__).resolve().parents[1]

    parser = argparse.ArgumentParser(description="Aggregate network OMB JSONs to a daily CSV.")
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
