#!/bin/bash
BENCH_DIR="/umbc/rs/pi_doit/users/elliotg2/benchmarking"
LOG_DIR="$BENCH_DIR/logs"

mkdir -p "$LOG_DIR"
cd "$BENCH_DIR" || exit 1

# Initialize conda base environment if available, otherwise fall back to system python3
if [ -f "$HOME/miniconda3/etc/profile.d/conda.sh" ]; then
    source "$HOME/miniconda3/etc/profile.d/conda.sh"
    conda activate base
elif [ -f "$HOME/anaconda3/etc/profile.d/conda.sh" ]; then
    source "$HOME/anaconda3/etc/profile.d/conda.sh"
    conda activate base
fi

mkdir -p "$BENCH_DIR/output"

# Submit-and-forget: master_bench.py resolves earlier manifests, skips nodes that still have
# a queued job of ours, submits one exclusive per-node job + one network pair per node,
# writes output/run_manifest_<ts>.json and exits within seconds/minutes.
# The PDF report is a SEPARATE scrontab entry (run_scrontab_report.sh).
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
python3 "$BENCH_DIR/master_bench.py" \
    --partitions 2018 2021 2024 \
    --stale-days 14 \
    > "$LOG_DIR/scrontab_run_$TIMESTAMP.log" 2>&1
BENCH_RC=$?

echo "$(date +"%Y-%m-%d %H:%M:%S") submitter rc=$BENCH_RC" >> "$LOG_DIR/scrontab_status.log"
