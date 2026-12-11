#!/bin/bash
# Scheduled daily PDF report (separate scrontab entry from run_scrontab_bench.sh, so a
# slow or broken benchmark run can never block the report). Builds from whatever JSON
# exists in output/; late-finishing jobs land on the correct day via their internal timestamp.
BENCH_DIR="/umbc/rs/pi_doit/users/elliotg2/benchmarking"
LOG_DIR="$BENCH_DIR/logs"

mkdir -p "$LOG_DIR"
cd "$BENCH_DIR" || exit 1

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

TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
# cwd is $BENCH_DIR, so run_report.sh's $SLURM_SUBMIT_DIR resolves to it.
env "${ENV_UNSET_ARGS[@]}" sbatch --wait run_report.sh \
    > "$LOG_DIR/report_submit_$TIMESTAMP.log" 2>&1
REPORT_RC=$?

echo "$(date +"%Y-%m-%d %H:%M:%S") report rc=$REPORT_RC" >> "$LOG_DIR/scrontab_status.log"
