# Cluster Benchmarking & Reporting Suite

Automated performance benchmarking and PDF report generation for the `chip-cpu` HPC cluster. Benchmark jobs run via Slurm and write structured JSON telemetry to `output/`. A modular Python + LaTeX (`pgfplots`) pipeline aggregates that telemetry into dated PDF reports and runs identically on the cluster or a local workstation.

## Subsystem Status

| Subsystem | Benchmark Script | Slurm Wrapper | Reporting Pipeline |
| :--- | :--- | :--- | :--- |
| **Storage (Ceph FIO)** | `storage_bench.py` | `run_storage_bench.sh` | Implemented (`parse_storage.py`, `storage.tex`) |
| **CPU** | `cpu_bench.py` | `run_cpu_bench.sh` | Pending |
| **Memory** | `memory_bench.py` | `run_memory_bench.sh` | Pending |
| **Network (OMB)** | `network_bench.py` | `run_network_bench.sh` | Pending |

---

## Repository Layout

```text
benchmarking/
├── master_bench.py             # Submit-and-forget coordinator (all nodes, manifests, network pairing)
├── cpu_bench.py                # CPU benchmark implementation
├── memory_bench.py             # Memory benchmark implementation
├── network_bench.py            # Network benchmark implementation (uses omb/)
├── storage_bench.py            # Ceph FIO storage benchmark (MiB/s)
├── run_node_bench.sh           # Per-node exclusive job: cpu -> memory -> storage (sequential)
├── run_cpu_bench.sh            # Slurm submission script for CPU
├── run_memory_bench.sh         # Slurm submission script for memory
├── run_network_bench.sh        # Slurm submission script for network
├── run_storage_bench.sh        # Slurm submission script for storage
├── run_scrontab_bench.sh       # Scheduled scrontab runner (benchmark submitter)
├── run_scrontab_report.sh      # Scheduled scrontab runner (daily PDF report)
├── run_report.sh               # Slurm submission script to compile PDF reports
├── omb/                        # OSU Micro-Benchmarks source/binaries
├── output/                     # Raw benchmark JSON results & benchmark Slurm logs (gitignored)
├── logs/                       # Scheduled run logs & report build logs (report_%j.{out,err})
├── venv/                       # Cluster Python virtual environment (gitignored)
├── old/                        # Deprecated/legacy scripts (excluded from active workflows)
└── reporting/                  # Modular JSON -> CSV -> LaTeX/pgfplots PDF pipeline
    ├── scripts/
    │   ├── build_report.py     # Main CLI: runs parsers, compiles LaTeX, archives PDF
    │   └── parse_storage.py    # Aggregates storage_fio_*.json -> CSVs + TeX tables/macros
    ├── tex/
    │   ├── main.tex            # Document preamble, shared pgfplots styles, \input sections
    │   ├── sections/
    │   │   └── storage.tex     # Storage section layout, figure floats, summary table
    │   └── graphs/
    │       ├── storage_daily_large.tex   # 2x2 groupplot: 1M block size (HDD/NVMe x R/W)
    │       └── storage_daily_small.tex   # 2x2 groupplot: 4k block size (HDD/NVMe x R/W)
    ├── build/                  # Ephemeral build directory (safe to wipe/regenerate)
    │   └── data/               # Auto-generated CSVs, *_meta.tex, *_summary_table.tex
    └── archive/                # Final dated PDFs (cluster_report_YYYY-MM-DD.pdf)
```

---

## Environments & Constraints

### HPC Cluster (`chip-cpu`)
* **Login nodes (`chip-login3`) do NOT support environment modules.** Running `module load` fails on login nodes, and LaTeX (`pdflatex`/`latexmk`) is not installed globally.
* **Compute node compilation is required.** Full PDF builds on the cluster must run inside a Slurm job (or interactive allocation) where `module load texLive/2026` is available.
* **Python environment:** Activate `./venv/bin/activate` before running benchmarks.
* **Standard Slurm directives** used across wrapper scripts:
  ```bash
  #SBATCH --cluster=chip-cpu
  #SBATCH --partition=support
  #SBATCH --account=pi_doit
  #SBATCH --qos=support
  ```

### Local Workstation Development
Report development and testing can be done entirely locally—`reporting/scripts/*.py` use only the Python standard library (no `venv` or `pip` installs required) and resolve all paths relative to the repo.

1. **Sync sample telemetry from the cluster** into the local (gitignored) `output/` directory:
   ```bash
   # macOS / Linux / WSL (pulls JSONs only, skips Slurm .out/.err logs)
   rsync -avz --include='*.json' --exclude='*' \
     elliotg2@chip-login3:<remote-repo-path>/output/ ./output/

   # Windows PowerShell (scp fallback)
   mkdir -Force .\output
   scp "elliotg2@chip-login3:<remote-repo-path>/output/*.json" .\output\
   ```
2. **Install a local LaTeX toolchain** with `pdflatex` on `PATH` (required packages: `pgfplots`, `pgfplotstable`, `booktabs`, `geometry`, `xcolor`, `hyperref`):
   * **Windows (recommended):** Install MiKTeX (`winget install -e --id MiKTeX.MiKTeX`), restart the terminal, and enable automatic package installs (`initexmf --set-config-value=[MPM]AutoInstall=yes`). `build_report.py` falls back to two passes of `pdflatex`, so `latexmk`/Perl is not needed.
   * **macOS:** MacTeX, or BasicTeX + `tlmgr install pgfplots pgfplotstable booktabs geometry xcolor hyperref latexmk`.
   * **Linux:** `texlive-pictures`, `texlive-latex-extra`, and `latexmk`.
3. **Build locally** (no `module load` or `sbatch` needed):
   ```bash
   python reporting/scripts/build_report.py
   ```
   Output PDFs are written to `reporting/archive/cluster_report_YYYY-MM-DD.pdf`.

---

## Running Benchmarks (Cluster)

Submit individual subsystem benchmarks from the repository root:

```bash
sbatch run_node_bench.sh        # cpu -> memory -> storage, sequentially, --exclusive
sbatch run_storage_bench.sh
sbatch run_cpu_bench.sh
sbatch run_memory_bench.sh
sbatch run_network_bench.sh
```

### Scheduled runs (submit-and-forget)

`run_scrontab_bench.sh` (daily scrontab entry) runs `master_bench.py`, which **submits jobs and exits** (no `sbatch --wait`):

1. **Resolve** earlier `output/run_manifest_*.json` files: queries `sacct` and updates job statuses.
2. **Stale cleanup:** cancels *our own* `PENDING` benchmark jobs older than `--stale-days` (default 14). Nothing else is ever cancelled, so queued jobs keep their place behind long-running user jobs.
3. **Every node** in partitions `2018 2021 2024` gets one `--exclusive` job (`bench_<node>`, `run_node_bench.sh`) that runs cpu → memory → storage **sequentially**. Nodes are skipped if down/drained, or if a `bench_<node>` job of ours is still pending/running.
4. **Network:** each node gets **one** partner (`net_<a>_<b>`, `run_network_bench.sh`, `--exclusive`). Busy nodes are paired with random idle partners so a pair rarely waits on two busy nodes; leftovers are paired idle–idle, then busy–busy. Nodes with a network job still queued are skipped.
5. Writes `output/run_manifest_<timestamp>.json`.

| Manifest status | Meaning |
| :--- | :--- |
| `skipped_down` | Node down/drained/maint/not responding (Slurm state recorded) |
| `skipped_already_queued` | Our job for this node from an earlier day is still queued/running (node is busy) |
| `submit_failed` | `sbatch` rejected the job (e.g. QOS submit limit); submitter exits with rc=2 |
| `submitted` → `pending` / `running` | Waiting in queue / running (updated on the next run) |
| `completed` | Job finished with exit 0 |
| `crashed` | `FAILED`, `TIMEOUT`, `OUT_OF_MEMORY`, `NODE_FAIL`, ... (`run_node_bench.sh` exits 1 if any test failed) |
| `cancelled` | Job was cancelled (e.g. stale cleanup) |
| `unpaired` | Odd node out in network pairing that day |

Useful commands:

```bash
python3 master_bench.py --dry-run          # show the plan, submit/cancel/write nothing
python3 master_bench.py --resolve-only     # refresh statuses in existing manifests only
python3 master_bench.py --nodes c18-01 c21-03 --skip-network
```

> **Methodology change:** data before the switch to `run_node_bench.sh` ran cpu/memory/storage **concurrently** on shared (non-exclusive) nodes and is not strictly comparable with later data. Manifests from the new scheme carry `"methodology": "sequential-exclusive-v2"`. `old/master_bench_fullmesh.py` is the previous full-mesh coordinator.

### Daily PDF report

`run_scrontab_report.sh` is a **separate** scrontab entry that submits `run_report.sh` (`sbatch --wait`), so a slow benchmark day can never block the PDF. Late-finishing jobs still land on the correct day because parsers use the JSON's internal timestamp. Both wrappers strip the scrontab job's `SLURM_*` allocation variables before submitting (keep in sync with `SLURM_ALLOC_ENV_VARS` in `master_bench.py`).

Example scrontab (`scrontab -e`):

```bash
#SCRON --job-name=master_bench
#SCRON --account=pi_doit
#SCRON --partition=support
#SCRON --qos=support
#SCRON --time=01:00:00
#SCRON --cpus-per-task=1
#SCRON --mem=2G
#SCRON --output=/umbc/rs/pi_doit/users/elliotg2/benchmarking/logs/scrontab_scheduler.out
#SCRON --error=/umbc/rs/pi_doit/users/elliotg2/benchmarking/logs/scrontab_scheduler.err
0 2 * * * /bin/bash /umbc/rs/pi_doit/users/elliotg2/benchmarking/run_scrontab_bench.sh

#SCRON --job-name=report_scheduler
#SCRON --account=pi_doit
#SCRON --partition=support
#SCRON --qos=support
#SCRON --time=00:30:00
#SCRON --cpus-per-task=1
#SCRON --mem=1G
#SCRON --output=/umbc/rs/pi_doit/users/elliotg2/benchmarking/logs/scrontab_report.out
#SCRON --error=/umbc/rs/pi_doit/users/elliotg2/benchmarking/logs/scrontab_report.err
0 4 * * * /bin/bash /umbc/rs/pi_doit/users/elliotg2/benchmarking/run_scrontab_report.sh
```

Job names for scheduled wrappers must **not** look like `bench_<node>` / `net_<node>_<node>`; only those patterns are treated as benchmark jobs (skip / stale-cancel logic).

Logs in `logs/`:

* `scrontab_run_<timestamp>.log`: submitter output (per-node / per-pair decisions)
* `report_submit_<timestamp>.log`: report `sbatch` output
* `report_<jobid>.out` / `.err`: report job output
* `scrontab_status.log`: one line per submitter run and per report run with exit codes

Per-node job logs: `output/node_bench_<jobid>.out/.err`; network: `output/network_bench_<jobid>.out/.err`.

---

## Telemetry & Data Conventions

### Timestamp Rule (Critical)
Always read the ISO-8601 `"timestamp"` field **inside** the JSON payload rather than relying on filename timestamps or filesystem `mtime`. Jobs frequently wait in the Slurm queue after submission, causing filename submission timestamps and file modification times to diverge from actual execution time.

### Storage Schema Reference (`output/storage_fio_*.json`)
* **Filename pattern:** `storage_fio_<node>_<job_id>_<YYYYMMDD>_<HHMMSS>.json`
* **Units:** Throughput in **MiB/s** (`bw_bytes / 1048576`, 20s runtime per subtest).
* **Workloads:** 12 subtests per Ceph volume (`ceph_hdd`, `ceph_nvme`):
  * `small`: `4k` block size, `64M` file (`1t`, `2t`, `4t`)
  * `large`: `1M` block size, `512M` file (`1t`, `2t`, `4t`)
  * Operations: `randread`, `randwrite`
* **Sample payload:**
  ```json
  {
    "timestamp": "2026-12-06T02:01:24-05:00",
    "node": "c24-44",
    "job_id": "890368",
    "volumes": {
      "ceph_hdd": {
        "randread_small_1t": 2.35,
        "randwrite_small_1t": 0.07,
        "randread_large_1t": 75.44,
        "...": "..."
      },
      "ceph_nvme": { "...": "..." }
    }
  }
  ```

---

## Reporting Pipeline

### Architecture & Data Flow
1. **Parse & Aggregate (`reporting/scripts/parse_<subsystem>.py`):** Reads raw JSONs from `output/`, filters by optional date window, computes daily aggregates, and writes into `reporting/build/data/`:
   * Daily CSVs (`<subsystem>_daily_*.csv`) with continuous calendar dates (`YYYY-MM-DD`). Missing days are emitted as `nan` rows so `pgfplots` (`unbounded coords=jump`) visibly breaks lines instead of interpolating across outages.
   * Metadata macro files (`<subsystem>_meta.tex`) for dynamic counts/date ranges.
   * Auto-generated LaTeX summary tables (`<subsystem>_summary_table.tex`).
2. **Modular LaTeX Assembly (`reporting/tex/`):**
   * `main.tex` defines shared typography, colorblind-safe series palettes, and reusable `pgfplots` styles (`dailyPlotStyle`), then `\input`s each subsystem's metadata and section file.
   * `sections/<subsystem>.tex` arranges text, figure captions, `\input{tex/graphs/...}`, and `\input{build/data/...}`.
   * `graphs/*.tex` contain standalone `tikzpicture` / `pgfplots` definitions reading exclusively from `build/data/*.csv`.
3. **Compile & Archive (`reporting/scripts/build_report.py`):** Runs `latexmk -pdf` if available, otherwise falls back to two `pdflatex` passes (to resolve shared legend references) with working directory `reporting/` and outputs to `reporting/build/`. Copies the finished PDF to `reporting/archive/cluster_report_YYYY-MM-DD.pdf`.

### Generating a Report

**1. Dry-run data parsing (no LaTeX required; works on login node or locally):**
```bash
python reporting/scripts/build_report.py --skip-compile
```
Inspect generated files in `reporting/build/data/` before compiling.

**2. Build the full PDF locally:**
```bash
python reporting/scripts/build_report.py
python reporting/scripts/build_report.py --days 7
```

**3. Build the full PDF on the cluster:**
```bash
# Full history
sbatch run_report.sh

# Rolling window (e.g., last 7 or 30 days)
sbatch run_report.sh --days 7

# Explicit date range and custom output filename
sbatch run_report.sh --since 2026-11-19 --until 2026-12-08 --output-name storage_nov_dec.pdf
```

Check cluster build logs in `logs/report_<job_id>.out` and retrieve the PDF from `reporting/archive/`.

### CLI Options (`build_report.py`)

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--input-dir` | `<repo>/output` | Directory containing raw benchmark JSON files |
| `--days N` | `None` (all data) | Limit report to the last `N` days (anchored to `--until` or today) |
| `--since YYYY-MM-DD` | `None` | Inclusive start date filter (uses internal JSON timestamp) |
| `--until YYYY-MM-DD` | `None` | Inclusive end date filter (uses internal JSON timestamp) |
| `--output-name FILE` | `cluster_report_<today>.pdf` | Filename saved inside `reporting/archive/` |
| `--skip-compile` | `False` | Run JSON parsers only; skip LaTeX compilation |

---

## Adding a New Subsystem to the Report

To add reporting for **CPU**, **Memory**, or **Network**, follow the exact pattern established by Storage:

1. **Inspect source schema & units:** Check `<subsystem>_bench.py` and sample JSONs in `output/` to confirm exact keys, units, scale differences across metrics, and filename glob patterns.
2. **Create `reporting/scripts/parse_<subsystem>.py`:**
   * Expose a `run_parse(input_dir, data_dir, days, since_str, until_str)` function matching `parse_storage.py`.
   * Parse internal JSON timestamps, fill missing calendar days with `nan`, and write:
     * `build/data/<subsystem>_daily_*.csv`
     * `build/data/<subsystem>_meta.tex` (subsystem-prefixed LaTeX macros to avoid name collisions)
     * `build/data/<subsystem>_summary_table.tex`
3. **Create graph file(s) in `reporting/tex/graphs/<subsystem>_*.tex`:**
   * Reuse `dailyPlotStyle` and shared color definitions from `main.tex`.
   * Split metrics with large scale differences into separate `groupplot` subplots or separate figure files rather than mixing them on one linear y-axis.
4. **Create `reporting/tex/sections/<subsystem>.tex`:**
   * Reference the new macros, `\input` the graph file(s), and `\input` the generated summary table.
5. **Wire into orchestration & main document:**
   * Import and invoke `parse_<subsystem>.run_parse(...)` in `reporting/scripts/build_report.py`.
   * Add `\input{build/data/<subsystem>_meta.tex}` in the preamble and `\input{tex/sections/<subsystem>.tex}` in the document body of `reporting/tex/main.tex`.
6. **Verify:** Run `python reporting/scripts/build_report.py` locally (or `--skip-compile` on `chip-login3` followed by `sbatch run_report.sh`).