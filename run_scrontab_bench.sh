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

TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
python3 "$BENCH_DIR/master_bench.py" \
    --partitions 2018 2021 2024 \
    --nodes-per-partition 4 \
    > "$LOG_DIR/scrontab_run_$TIMESTAMP.log" 2>&1
