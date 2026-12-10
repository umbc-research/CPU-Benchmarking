#!/usr/bin/env python3
"""Parse memory_*.json (STREAM) files into per-partition daily CSVs and LaTeX summary files."""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import mean

# Slurm partitions are named after the node generation; node names are <prefix>-<nn>
PARTITIONS = ("2018", "2021", "2024")
NODE_PREFIX_TO_PARTITION = {"c18": "2018", "c21": "2021", "c24": "2024"}

METRICS = ("copy_gbps", "scale_gbps", "add_gbps", "triad_gbps")

METRIC_LABELS = {
    "copy_gbps": "Copy",
    "scale_gbps": "Scale",
    "add_gbps": "Add",
    "triad_gbps": "Triad",
}


def parse_iso_date(ts: str) -> date:
    cleaned = ts.strip().replace("Z", "+00:00")
    return datetime.fromisoformat(cleaned).date()


def partition_for_node(node: str) -> str | None:
    return NODE_PREFIX_TO_PARTITION.get(node.split("-")[0])


def load_records(
    input_dir: Path,
    since: date | None = None,
    until: date | None = None,
) -> list[dict]:
    records = []
    skipped = 0

    for path in sorted(input_dir.glob("memory_*.json")):
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            run_date = parse_iso_date(data["timestamp"])
            partition = partition_for_node(data["node"])
            if partition is None:
                raise ValueError(f"unknown partition for node {data['node']!r}")
        except Exception as exc:
            print(f"[warn] Skipping {path.name}: {exc}")
            skipped += 1
            continue

        if since and run_date < since:
            continue
        if until and run_date > until:
            continue

        data["_run_date"] = run_date
        data["_partition"] = partition
        records.append(data)

    if skipped:
        print(f"[info] Skipped {skipped} unreadable/invalid JSON file(s).")
    return records


def build_daily_aggregates(records: list[dict]) -> dict[str, dict[date, dict[str, list[float]]]]:
    # grouped[partition][date][metric] -> list of floats
    grouped: dict[str, dict[date, dict[str, list[float]]]] = {
        part: defaultdict(lambda: defaultdict(list)) for part in PARTITIONS
    }

    for rec in records:
        run_date: date = rec["_run_date"]
        for metric in METRICS:
            val = rec.get(metric)
            if isinstance(val, (int, float)):
                grouped[rec["_partition"]][run_date][metric].append(float(val))

    return grouped


def date_span(start: date, end: date) -> list[date]:
    days = []
    cur = start
    while cur <= end:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def write_partition_csv(
    out_path: Path,
    part_data: dict[date, dict[str, list[float]]],
    all_dates: list[date],
) -> None:
    fieldnames = ["date", "n_runs"] + [f"{m}_mean" for m in METRICS]

    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()

        for d in all_dates:
            day_metrics = part_data.get(d)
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
        f"\\newcommand{{\\memoryRunCount}}{{{len(records)}}}",
        f"\\newcommand{{\\memoryNodeCount}}{{{len(nodes)}}}",
        f"\\newcommand{{\\memoryDayCount}}{{{active_days}}}",
    ]
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def overall_daily_mean(part_data: dict[date, dict[str, list[float]]], metric: str) -> str:
    daily_means = [mean(day_map[metric]) for day_map in part_data.values() if day_map.get(metric)]
    return f"{mean(daily_means):.2f}" if daily_means else "--"


def triad_worst_day(part_data: dict[date, dict[str, list[float]]]) -> str:
    daily_means = [
        (d, mean(day_map["triad_gbps"]))
        for d, day_map in part_data.items()
        if day_map.get("triad_gbps")
    ]
    if not daily_means:
        return "--"
    worst_day, worst_val = min(daily_means, key=lambda pair: pair[1])
    return f"{worst_val:.2f} ({worst_day.strftime('%m/%d')})"


def write_summary_table_tex(
    out_path: Path,
    grouped: dict[str, dict[date, dict[str, list[float]]]],
    records: list[dict],
) -> None:
    rows = []
    for part in PARTITIONS:
        part_records = [r for r in records if r["_partition"] == part]
        cores_counter = Counter(r.get("cores") for r in part_records if r.get("cores"))
        cores = str(cores_counter.most_common(1)[0][0]) if cores_counter else "--"
        kernel_means = " & ".join(overall_daily_mean(grouped[part], m) for m in METRICS)
        rows.append(
            f"{part} & {cores} & {len(part_records)} & {kernel_means} & {triad_worst_day(grouped[part])} \\\\"
        )

    kernel_headers = " & ".join(METRIC_LABELS[m] for m in METRICS)
    tex = "\n".join(
        [
            "\\begin{table}[htbp]",
            "\\centering",
            "\\small",
            "\\caption{Memory (STREAM) summary by Slurm partition (GB/s). Kernel columns show the mean of daily mean bandwidth; Triad Worst Day shows the lowest daily mean triad bandwidth in the reporting window.}",
            "\\begin{tabular}{@{}lrrrrrrr@{}}",
            "\\toprule",
            f"Partition & Cores & Runs & {kernel_headers} & Triad Worst Day \\\\",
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
        raise RuntimeError(f"No matching memory_*.json files found in {input_dir}")

    all_run_dates = sorted({r["_run_date"] for r in records})
    start_date, end_date = all_run_dates[0], all_run_dates[-1]
    calendar_dates = date_span(start_date, end_date)
    grouped = build_daily_aggregates(records)

    data_dir.mkdir(parents=True, exist_ok=True)
    for part in PARTITIONS:
        write_partition_csv(data_dir / f"memory_daily_{part}.csv", grouped[part], calendar_dates)

    write_meta_tex(
        data_dir / "memory_meta.tex",
        records=records,
        start_date=start_date,
        end_date=end_date,
        active_days=len(all_run_dates),
    )
    write_summary_table_tex(data_dir / "memory_summary_table.tex", grouped, records)

    print(
        f"[ok] Parsed {len(records)} memory runs across {len(all_run_dates)} active days "
        f"({start_date} to {end_date}) -> {data_dir}"
    )
    return {"start_date": start_date, "end_date": end_date, "runs": len(records)}


def main() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    reporting_dir = Path(__file__).resolve().parents[1]

    parser = argparse.ArgumentParser(description="Aggregate memory STREAM JSONs to daily CSVs.")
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
