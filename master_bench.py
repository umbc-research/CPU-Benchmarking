import argparse
import concurrent.futures
from datetime import datetime
import glob
import itertools
import json
import logging
import os
import random
import re
import subprocess
import sys

# Slurm node states that cannot reliably accept immediate benchmark jobs
UNAVAILABLE_STATE_TOKENS = (
    "down",
    "drain",
    "fail",
    "maint",
    "power",
    "unk",
    "not_resp",
    "inval",
)

# Environment variables set by an active Slurm/scrontab allocation that should not
# bleed into child sbatch submissions
SLURM_ALLOC_ENV_VARS = {
    "SLURM_JOB_ID",
    "SLURM_JOBID",
    "SLURM_NODELIST",
    "SLURM_JOB_NODELIST",
    "SLURM_NNODES",
    "SLURM_JOB_NUM_NODES",
    "SLURM_CPUS_ON_NODE",
    "SLURM_CPUS_PER_TASK",
    "SLURM_MEM_PER_NODE",
    "SLURM_MEM_PER_CPU",
    "SLURM_NTASKS",
    "SLURM_TASKS_PER_NODE",
    "SLURM_TRES_PER_TASK",
    "SLURM_STEP_ID",
    "SLURM_LOCALID",
    "SLURM_PROCID",
    "SLURM_NODEID",
    "SLURM_EXPORT_ENV",
}


def get_clean_slurm_env():
    """Returns a copy of os.environ without parent Slurm allocation constraints."""
    return {k: v for k, v in os.environ.items() if k not in SLURM_ALLOC_ENV_VARS}


def setup_loggers(timestamp):
    os.makedirs("output", exist_ok=True)

    full_logger = logging.getLogger("FullLog")
    full_logger.setLevel(logging.DEBUG)
    full_logger.handlers.clear()
    full_logger.addHandler(logging.FileHandler(f"output/bench_full_{timestamp}.log"))

    simple_logger = logging.getLogger("SimpleLog")
    simple_logger.setLevel(logging.INFO)
    simple_logger.handlers.clear()
    simple_logger.addHandler(logging.FileHandler(f"output/bench_simple_{timestamp}.log"))
    simple_logger.addHandler(logging.StreamHandler(sys.stdout))

    return simple_logger, full_logger


def is_state_available(state):
    """Checks if a Slurm node state is schedulable."""
    s = state.strip().lower()
    if not s or s.endswith("*"):
        return False
    return not any(token in s for token in UNAVAILABLE_STATE_TOKENS)


def get_partition_nodes(partition, cluster, full_logger):
    """Queries sinfo for individual nodes and states in a given partition."""
    cmd = [
        "sinfo",
        f"--cluster={cluster}",
        "--noheader",
        f"--partition={partition}",
        "--format=%n|%T",
    ]
    full_logger.debug(f"Querying partition '{partition}': {' '.join(cmd)}")
    result = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=get_clean_slurm_env(),
    )
    if result.returncode != 0:
        full_logger.error(f"sinfo failed for partition {partition}: {result.stderr.strip()}")
        return {}

    node_states = {}
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line or "|" not in line:
            continue
        node_name, state = line.split("|", 1)
        node_name = node_name.strip()
        state = state.strip().lower()
        node_states.setdefault(node_name, set()).add(state)

    # Keep only nodes where every reported state is available
    available_nodes = {}
    for node_name, states in node_states.items():
        if all(is_state_available(st) for st in states):
            # Pick a representative state string
            available_nodes[node_name] = sorted(states)[0]

    return available_nodes


def select_random_nodes_by_partition(partitions, nodes_per_partition, cluster, simple_logger, full_logger):
    """Selects up to `nodes_per_partition` random healthy nodes per partition."""
    selected_by_partition = {}
    node_state_map = {}
    all_selected_nodes = []

    for part in partitions:
        available = get_partition_nodes(part, cluster, full_logger)
        if not available:
            simple_logger.warning(f"[WARNING] No available nodes found in partition '{part}'.")
            selected_by_partition[part] = []
            continue

        # Tier nodes so idle nodes are chosen first, avoiding queue delays on busy nodes
        idle_nodes = [n for n, st in available.items() if st == "idle"]
        mixed_nodes = [n for n, st in available.items() if st.startswith("mix")]
        other_nodes = [
            n for n, st in available.items()
            if n not in idle_nodes and n not in mixed_nodes
        ]

        random.shuffle(idle_nodes)
        random.shuffle(mixed_nodes)
        random.shuffle(other_nodes)

        candidates = idle_nodes + mixed_nodes + other_nodes
        chosen = sorted(candidates[:nodes_per_partition])

        if len(chosen) < nodes_per_partition:
            simple_logger.warning(
                f"[WARNING] Partition '{part}' only had {len(chosen)}/{nodes_per_partition} available nodes."
            )

        selected_by_partition[part] = chosen
        for n in chosen:
            node_state_map[n] = available[n]
            if n not in all_selected_nodes:
                all_selected_nodes.append(n)

        formatted = ", ".join(f"{n} ({available[n]})" for n in chosen)
        simple_logger.info(f"Partition [{part}]: {formatted}")

    return selected_by_partition, node_state_map, all_selected_nodes


def run_sbatch_wait(cmd, full_logger, description):
    """Executes sbatch --wait and extracts the numeric Slurm Job ID."""
    full_logger.debug(f"\n{'='*50}\n[START] {description}\nCMD: {' '.join(cmd)}")
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=get_clean_slurm_env(),
        )
        full_logger.debug(result.stdout)
        full_logger.debug(f"[END] {description} - Exit: {result.returncode}\n{'='*50}")

        job_id = "unknown"
        for line in result.stdout.splitlines():
            match = re.search(r"Submitted batch job (\d+)", line)
            if match:
                job_id = match.group(1)
                break

        return result.returncode, job_id
    except Exception as e:
        full_logger.error(f"[SYSTEM ERROR] {description}: {str(e)}")
        return -1, "unknown"


def find_job_json(base_prefix):
    """Finds the timestamped JSON output file for a completed Slurm job."""
    matches = sorted(glob.glob(f"{base_prefix}_*.json"))
    if matches:
        return matches[-1]
    return f"{base_prefix}.json"


def safe_read_json(filepath):
    """Reads a generated benchmark JSON file directly from disk."""
    if not os.path.exists(filepath):
        return {"error": f"Output file {filepath} not found. Job crashed or failed."}
    try:
        with open(filepath, "r") as f:
            return json.load(f)
    except Exception as e:
        return {"error": f"Failed to parse {filepath}: {str(e)}"}


def main():
    # Ensure relative paths (output/, run_*.sh) resolve relative to this script's directory
    script_dir = os.path.dirname(os.path.abspath(__file__))
    os.chdir(script_dir)

    parser = argparse.ArgumentParser(description="Parallel Master Benchmark Runner")
    parser.add_argument(
        "--partitions",
        nargs="+",
        default=["2018", "2021", "2024"],
        help="Partitions to sample nodes from (default: 2018 2021 2024)",
    )
    parser.add_argument(
        "--nodes-per-partition",
        type=int,
        default=4,
        help="Number of random nodes to pick per partition (default: 4)",
    )
    parser.add_argument(
        "--nodes",
        nargs="+",
        default=None,
        help="Optional explicit node list (overrides partition sampling)",
    )
    parser.add_argument(
        "--network-scope",
        choices=["all", "intra-partition"],
        default="all",
        help="Run pairwise network tests across all selected nodes or within each partition (default: all)",
    )
    parser.add_argument(
        "--skip-network",
        action="store_true",
        help="Skip Phase 2 cross-node network benchmarks",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Select nodes and print planned jobs without submitting to Slurm",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Optional RNG seed for reproducible node selection",
    )
    parser.add_argument(
        "--reservation",
        type=str,
        default=None,
        help="Optional Slurm reservation name",
    )
    args = parser.parse_args()

    if args.seed is not None:
        random.seed(args.seed)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    simple_logger, full_logger = setup_loggers(timestamp)

    cluster = "chip-cpu"
    res_label = f"RESERVATION: {args.reservation}" if args.reservation else "LIVE CLUSTER (No Reservation)"
    simple_logger.info(f"--- Starting Benchmark Suite | Mode: {res_label} ---")

    if args.nodes:
        target_nodes = list(dict.fromkeys(args.nodes))
        selected_by_partition = {"manual": target_nodes}
        node_state_map = {n: "manual" for n in target_nodes}
        simple_logger.info(f"Manual Target Nodes: {', '.join(target_nodes)}")
    else:
        simple_logger.info(
            f"Selecting {args.nodes_per_partition} random nodes per partition: {', '.join(args.partitions)}"
        )
        selected_by_partition, node_state_map, target_nodes = select_random_nodes_by_partition(
            args.partitions, args.nodes_per_partition, cluster, simple_logger, full_logger
        )

    if not target_nodes:
        simple_logger.error("No target nodes available to benchmark. Exiting.")
        sys.exit(1)

    simple_logger.info(f"Total Target Nodes ({len(target_nodes)}): {', '.join(target_nodes)}\n")

    # Build Phase 2 pairs
    if args.skip_network or len(target_nodes) < 2:
        node_pairs = []
    elif args.network_scope == "intra-partition" and not args.nodes:
        node_pairs = []
        for part, p_nodes in selected_by_partition.items():
            node_pairs.extend(itertools.combinations(p_nodes, 2))
    else:
        node_pairs = list(itertools.combinations(target_nodes, 2))

    if args.dry_run:
        simple_logger.info(f"[DRY RUN] Would run {len(target_nodes) * 3} single-node jobs.")
        simple_logger.info(f"[DRY RUN] Would run {len(node_pairs)} pairwise network jobs ({args.network_scope}).")
        sys.exit(0)

    master_results = {
        "metadata": {
            "timestamp": timestamp,
            "cluster": cluster,
            "reservation": args.reservation or "NONE",
            "partitions": selected_by_partition,
            "node_states": node_state_map,
            "nodes": target_nodes,
        },
        "single_node_benchmarks": {node: {} for node in target_nodes},
        "network_benchmarks": {},
    }

    base_slurm = [
        "sbatch",
        "--wait",
        f"--cluster={cluster}",
        "--partition=support",
        "--qos=support",
        "--account=pi_doit",
        f"--export=ALL,BENCH_TIMESTAMP={timestamp}",
    ]
    if args.reservation:
        base_slurm.append(f"--reservation={args.reservation}")

    # ==========================================
    # Phase 1: Parallel Single-Node Benchmarks
    # ==========================================
    simple_logger.info("=== PHASE 1: Single-Node Benchmarks (CPU, Memory, Storage) ===")

    single_node_tasks = []
    for node in target_nodes:
        single_node_tasks.append((node, "cpu", "run_cpu_bench.sh", f"output/cpu_{node}_"))
        single_node_tasks.append((node, "memory", "run_memory_bench.sh", f"output/memory_{node}_"))
        single_node_tasks.append((node, "storage", "run_storage_bench.sh", f"output/storage_fio_{node}_"))

    def run_single_benchmark(task):
        node, test_type, script_name, prefix = task
        cmd = base_slurm + [f"--nodelist={node}", f"--job-name={test_type}_{node}", script_name]
        code, job_id = run_sbatch_wait(cmd, full_logger, f"{test_type.upper()} Bench on {node}")
        return node, test_type, code, job_id, prefix

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(single_node_tasks))) as executor:
        futures = [executor.submit(run_single_benchmark, task) for task in single_node_tasks]
        for future in concurrent.futures.as_completed(futures):
            node, test_type, code, job_id, prefix = future.result()

            target_json = find_job_json(f"{prefix}{job_id}")
            data = safe_read_json(target_json)
            if isinstance(data, dict):
                data.setdefault("slurm_job_id", job_id)
            master_results["single_node_benchmarks"][node][test_type] = data

            if code == 0 and "error" not in data:
                simple_logger.info(f"[SUCCESS] {node} [{test_type.upper()}] (Job {job_id}): Benchmark completed.")
            else:
                simple_logger.info(
                    f"[FAILED]  {node} [{test_type.upper()}] (Job {job_id}): Error: {data.get('error', 'Crashed')}"
                )

    # ==========================================
    # Phase 2: Parallel Cross-Node Network Matrix
    # ==========================================
    simple_logger.info("\n=== PHASE 2: Cross-Node Bandwidth Matrix ===")
    if not node_pairs:
        simple_logger.info("Skipping Phase 2: Disabled or fewer than 2 nodes available.")
    else:
        simple_logger.info(f"Running {len(node_pairs)} pairwise network tests (scope: {args.network_scope})...")

        def run_net_benchmark(pair):
            src, dest = pair
            cmd = base_slurm + [
                "--exclusive",
                f"--nodelist={src},{dest}",
                f"--job-name=net_{src}_{dest}",
                "run_network_bench.sh",
            ]
            code, job_id = run_sbatch_wait(cmd, full_logger, f"Bandwidth {src} <-> {dest}")
            return src, dest, code, job_id

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(node_pairs))) as executor:
            futures = [executor.submit(run_net_benchmark, pair) for pair in node_pairs]
            for future in concurrent.futures.as_completed(futures):
                src, dest, code, job_id = future.result()

                target_json = find_job_json(f"output/network_omb_{job_id}")
                data = safe_read_json(target_json)
                if isinstance(data, dict):
                    data.setdefault("slurm_job_id", job_id)
                master_results["network_benchmarks"][f"{src}_to_{dest}"] = data

                if code == 0 and "error" not in data:
                    gbps = data.get("peak_bandwidth_gbps", "Unknown")
                    lat = data.get("latency_us", "Unknown")
                    simple_logger.info(
                        f"[SUCCESS] {src} <-> {dest} (Job {job_id}): Peak BW: {gbps} Gbps | Latency: {lat} us"
                    )
                else:
                    simple_logger.info(
                        f"[FAILED]  {src} <-> {dest} (Job {job_id}): Error: {data.get('error', 'Crashed')}"
                    )

    # ==========================================
    # Output Master Results
    # ==========================================
    master_json_path = f"output/master_results_{timestamp}.json"
    with open(master_json_path, "w") as f:
        json.dump(master_results, f, indent=2)

    simple_logger.info("\n=== BENCHMARK SUITE COMPLETE ===")
    simple_logger.info(f"Master JSON saved to: {master_json_path}")


if __name__ == "__main__":
    main()
