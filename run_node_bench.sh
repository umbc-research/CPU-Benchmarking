#!/bin/bash
#SBATCH --job-name=node_bench
#SBATCH --output=./output/node_bench_%j.out
#SBATCH --error=./output/node_bench_%j.err
#SBATCH --cluster=chip-cpu
#SBATCH --nodes=1
#SBATCH --exclusive
#SBATCH --partition=support
#SBATCH --account=pi_doit
#SBATCH --qos=support
#SBATCH --time=00:45:00
#SBATCH --mem=16G

# Runs CPU -> Memory -> Storage sequentially on one exclusively allocated node,
# so the tests never compete with each other (or with other users' jobs).
# Each benchmark still writes its own JSON (cpu_/memory_/storage_fio_<node>_<jobid>_<ts>.json),
# so the reporting parsers are unchanged. No `set -e`: one failed test does not skip the rest.

export OMP_NUM_THREADS=${SLURM_CPUS_ON_NODE:-$(nproc)}
export MKL_NUM_THREADS=$OMP_NUM_THREADS
export OPENBLAS_NUM_THREADS=$OMP_NUM_THREADS

cd "$SLURM_SUBMIT_DIR" || exit 1

# Load fio if available via environment modules (needed by storage_bench.py)
module load fio 2>/dev/null || true

source venv/bin/activate

FAILED=()
for TEST in cpu memory storage; do
    echo "===== [$(date +"%Y-%m-%d %H:%M:%S")] START $TEST on $(hostname -s) ====="
    python "${TEST}_bench.py"
    RC=$?
    echo "===== [$(date +"%Y-%m-%d %H:%M:%S")] END $TEST rc=$RC ====="
    if [ $RC -ne 0 ]; then
        FAILED+=("$TEST")
    fi
done

if [ ${#FAILED[@]} -gt 0 ]; then
    echo "FAILED TESTS: ${FAILED[*]}"
    exit 1
fi
echo "ALL TESTS PASSED"
