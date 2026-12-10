#!/bin/bash
#SBATCH --job-name=bench_report
#SBATCH --output=./logs/report_%j.out
#SBATCH --error=./logs/report_%j.err
#SBATCH --cluster=chip-cpu
#SBATCH --nodes=1
#SBATCH --partition=support
#SBATCH --account=pi_doit
#SBATCH --qos=support
#SBATCH --time=00:10:00
#SBATCH --mem=4G

set -euo pipefail

cd "$SLURM_SUBMIT_DIR"

module load texLive/2026
source venv/bin/activate

python reporting/scripts/build_report.py "$@"
