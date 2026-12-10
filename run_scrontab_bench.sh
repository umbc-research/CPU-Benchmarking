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
BENCH_RC=$?

# ── Daily PDF report ──
# Submitted as its own Slurm job (own resources, own logs/report_<jobid>.out/.err).
# Runs even if the benchmarks exited non-zero, since partial data is still worth reporting.
# A report failure is logged but never affects the benchmark run above.

# This scrontab job is itself a Slurm allocation, so strip its allocation variables before
# calling sbatch, otherwise the child job can inherit this job's node/memory/CPU constraints.
# Keep in sync with SLURM_ALLOC_ENV_VARS in master_bench.py.
SLURM_ALLOC_ENV_VARS=(
    SLURM_JOB_ID SLURM_JOBID SLURM_NODELIST SLURM_JOB_NODELIST SLURM_NNODES
    SLURM_JOB_NUM_NODES SLURM_CPUS_ON_NODE SLURM_CPUS_PER_TASK SLURM_MEM_PER_NODE
    SLURM_MEM_PER_CPU SLURM_NTASKS SLURM_TASKS_PER_NODE SLURM_TRES_PER_TASK
    SLURM_STEP_ID SLURM_LOCALID SLURM_PROCID SLURM_NODEID SLURM_EXPORT_ENV
)
ENV_UNSET_ARGS=()
for var in "${SLURM_ALLOC_ENV_VARS[@]}"; do
    ENV_UNSET_ARGS+=(-u "$var")
done

# cwd is $BENCH_DIR (set above), so run_report.sh's $SLURM_SUBMIT_DIR resolves to it.
# $LOG_DIR already exists, which run_report.sh's ./logs/ output paths require.
env "${ENV_UNSET_ARGS[@]}" sbatch --wait run_report.sh \
    > "$LOG_DIR/report_submit_$TIMESTAMP.log" 2>&1
REPORT_RC=$?

echo "$(date +"%Y-%m-%d %H:%M:%S") benchmarks rc=$BENCH_RC, report rc=$REPORT_RC" \
    >> "$LOG_DIR/scrontab_status.log"
