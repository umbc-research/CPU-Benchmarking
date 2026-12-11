"""Submit-and-forget benchmark coordinator for chip-cpu.

Each run (normally triggered daily by scrontab):
  1. Resolves statuses of jobs recorded in earlier run manifests (via sacct).
  2. Cancels OUR OWN pending benchmark jobs older than --stale-days (default 14).
  3. Queries every node in the target partitions and classifies it:
       skipped_down            - node is down/drained/etc. (never submitted)
       skipped_already_queued  - a job of ours for this node is still pending/running
       submitted               - one exclusive job: cpu -> memory -> storage (run_node_bench.sh)
       submit_failed           - sbatch rejected the job (e.g. QOS submit limit)
  4. Pairs nodes for one network test each (busy nodes paired with idle partners).
  5. Writes output/run_manifest_<timestamp>.json and exits (no --wait).

Later status values (filled in by --resolve on subsequent runs):
  pending, running, completed, crashed, cancelled
"""

import argparse
from datetime import datetime, timedelta
import glob
import json
import logging
import os
import random
import re
import subprocess
import sys

CLUSTER = "chip-cpu"
NODE_JOB_PREFIX = "bench_"
NET_JOB_PREFIX = "net_"
NODE_SCRIPT = "run_node_bench.sh"
NET_SCRIPT = "run_network_bench.sh"
MANIFEST_GLOB = "output/run_manifest_*.json"
NODE_NAME_PATTERN = r"[A-Za-z]+\d+-\d+"  # e.g. c18-01, c24-52
BENCH_JOB_NAME_RE = re.compile(
    rf"^(?:{NODE_JOB_PREFIX}{NODE_NAME_PATTERN}|{NET_JOB_PREFIX}{NODE_NAME_PATTERN}_{NODE_NAME_PATTERN})$"
)

# Slurm node states that cannot accept benchmark jobs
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

# sacct states -> manifest status
SACCT_STATUS_MAP = {
    "PENDING": "pending",
    "REQUEUED": "pending",
    "RUNNING": "running",
    "COMPLETING": "running",
    "COMPLETED": "completed",
    "FAILED": "crashed",
    "TIMEOUT": "crashed",
    "OUT_OF_MEMORY": "crashed",
    "NODE_FAIL": "crashed",
    "BOOT_FAIL": "crashed",
    "DEADLINE": "crashed",
    "PREEMPTED": "crashed",
    "CANCELLED": "cancelled",
}
FINAL_STATUSES = {"completed", "crashed", "cancelled", "skipped_down",
                  "skipped_already_queued", "submit_failed", "unpaired"}

# Environment variables set by an active Slurm/scrontab allocation that should not
# bleed into child sbatch submissions (keep in sync with run_scrontab_bench.sh)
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


def run_cmd(cmd, log):
    """Runs a Slurm CLI command; returns (returncode, stdout, stderr)."""
    log.debug(f"CMD: {' '.join(cmd)}")
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=get_clean_slurm_env(),
        )
    except FileNotFoundError as e:
        log.debug(f"  -> not found: {e}")
        return 127, "", str(e)
    log.debug(f"  -> rc={res.returncode}\n{res.stdout}{res.stderr}")
    return res.returncode, res.stdout, res.stderr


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


def classify_state(state):
    """Returns 'down', 'idle', or 'busy' for a Slurm node state string."""
    if not is_state_available(state):
        return "down"
    return "idle" if state.strip().lower() == "idle" else "busy"


def get_partition_nodes(partition, log):
    """Returns {node: state} for every node in a partition (including down ones).

    If sinfo reports a node with several states, an unavailable one wins.
    """
    rc, out, err = run_cmd(
        ["sinfo", f"--cluster={CLUSTER}", "--noheader", f"--partition={partition}", "--format=%n|%T"],
        log,
    )
    if rc != 0:
        log.error(f"sinfo failed for partition {partition}: {err.strip()}")
        return {}

    node_states = {}
    for line in out.splitlines():
        if "|" not in line:
            continue  # skips 'CLUSTER: chip-cpu' header lines
        node, state = (x.strip() for x in line.split("|", 1))
        node_states.setdefault(node, set()).add(state.lower())

    result = {}
    for node, states in node_states.items():
        bad = [s for s in states if not is_state_available(s)]
        result[node] = sorted(bad)[0] if bad else sorted(states)[0]
    return result


def get_our_queued_jobs(log):
    """Returns our pending/running benchmark jobs as a list of dicts (id, name, state, submit)."""
    user = os.environ.get("USER", "")
    rc, out, err = run_cmd(
        ["squeue", f"--cluster={CLUSTER}", f"--user={user}", "--noheader",
         "--states=PENDING,RUNNING,CONFIGURING,COMPLETING,REQUEUED",
         "--format=%i|%j|%T|%V"],
        log,
    )
    if rc != 0:
        raise RuntimeError(f"squeue failed (rc={rc}): {err.strip()}")

    jobs = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 4:
            continue
        job_id, name, state, submit = parts
        # Only our benchmark jobs: bench_<node> or net_<node>_<node> (not e.g. bench_report)
        if not BENCH_JOB_NAME_RE.match(name):
            continue
        try:
            submit_dt = datetime.fromisoformat(submit)
        except ValueError:
            submit_dt = None
        jobs.append({"id": job_id, "name": name, "state": state, "submit": submit_dt})
    return jobs


def cancel_stale_jobs(queued_jobs, stale_days, dry_run, simple_log, log):
    """Cancels OUR pending benchmark jobs older than stale_days. Returns the remaining jobs."""
    if stale_days <= 0:
        return queued_jobs
    cutoff = datetime.now() - timedelta(days=stale_days)
    remaining = []
    for job in queued_jobs:
        is_stale = job["state"] == "PENDING" and job["submit"] is not None and job["submit"] < cutoff
        if not is_stale:
            remaining.append(job)
            continue
        age = (datetime.now() - job["submit"]).days
        if dry_run:
            simple_log.info(f"[DRY RUN] Would cancel stale job {job['id']} ({job['name']}, pending {age}d)")
            remaining.append(job)
            continue
        rc, _, err = run_cmd(["scancel", f"--cluster={CLUSTER}", job["id"]], log)
        if rc == 0:
            simple_log.info(f"[STALE] Cancelled job {job['id']} ({job['name']}, pending {age}d)")
        else:
            simple_log.warning(f"[STALE] Failed to cancel {job['id']}: {err.strip()}")
            remaining.append(job)
    return remaining


def query_sacct(job_ids, log):
    """Returns {job_id: (manifest_status, raw_state, exit_code)} for the given job IDs."""
    results = {}
    ids = sorted(set(job_ids))
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        rc, out, err = run_cmd(
            ["sacct", f"--clusters={CLUSTER}", "--allocations", "--noheader", "--parsable2",
             "--starttime=now-60days", f"--jobs={','.join(chunk)}",
             "--format=JobID,State,ExitCode"],
            log,
        )
        if rc != 0:
            log.error(f"sacct failed: {err.strip()}")
            continue
        for line in out.splitlines():
            parts = line.split("|")
            if len(parts) != 3:
                continue
            job_id, raw_state, exit_code = parts
            base_state = raw_state.split()[0] if raw_state else ""
            results[job_id] = (SACCT_STATUS_MAP.get(base_state, "unknown"), raw_state, exit_code)
    return results


def resolve_manifests(dry_run, simple_log, log):
    """Updates statuses in earlier run manifests that still have unresolved jobs."""
    manifests = {}
    pending_ids = set()
    for path in sorted(glob.glob(MANIFEST_GLOB)):
        try:
            with open(path, "r") as f:
                data = json.load(f)
        except Exception as e:
            log.error(f"Unreadable manifest {path}: {e}")
            continue
        entries = list(data.get("nodes", {}).values()) + list(data.get("network", {}).values())
        open_ids = [e["job_id"] for e in entries if e.get("job_id") and e.get("status") not in FINAL_STATUSES]
        if open_ids:
            manifests[path] = data
            pending_ids.update(open_ids)

    if not pending_ids:
        simple_log.info("No unresolved jobs in earlier manifests.")
        return

    states = query_sacct(pending_ids, log)
    for path, data in manifests.items():
        changes = 0
        for entry in list(data.get("nodes", {}).values()) + list(data.get("network", {}).values()):
            job_id = entry.get("job_id")
            if not job_id or entry.get("status") in FINAL_STATUSES or job_id not in states:
                continue
            status, raw_state, exit_code = states[job_id]
            if entry.get("status") != status:
                changes += 1
            entry.update({"status": status, "slurm_state": raw_state, "exit_code": exit_code})
        data.setdefault("metadata", {})["last_resolved"] = datetime.now().isoformat(timespec="seconds")
        simple_log.info(f"Resolved {os.path.basename(path)}: {changes} status change(s)")
        if not dry_run:
            with open(path, "w") as f:
                json.dump(data, f, indent=2)



def build_network_pairs(candidates, node_class, rng):
    """Pairs each busy node with a random idle partner, then idle-idle, then busy-busy.

    Each node appears in at most one pair, so no pair waits on two busy nodes unless
    busy nodes outnumber idle ones. Returns (pairs, unpaired_nodes).
    """
    idle = [n for n in candidates if node_class[n] == "idle"]
    busy = [n for n in candidates if node_class[n] != "idle"]
    rng.shuffle(idle)
    rng.shuffle(busy)

    pairs = []
    while busy and idle:
        pairs.append(tuple(sorted((busy.pop(), idle.pop()))))
    for pool in (idle, busy):
        while len(pool) >= 2:
            pairs.append(tuple(sorted((pool.pop(), pool.pop()))))
    unpaired = idle + busy
    return sorted(pairs), unpaired


def submit_job(extra_args, script, base_slurm, log):
    """Submits a job with --parsable (no --wait). Returns (job_id or None, error message)."""
    cmd = base_slurm + extra_args + [script]
    rc, out, err = run_cmd(cmd, log)
    if rc != 0:
        return None, (err or out).strip()[:300]
    job_id = out.strip().splitlines()[-1].split(";")[0].strip() if out.strip() else ""
    if not job_id.isdigit():
        return None, f"Unexpected sbatch output: {out.strip()[:200]}"
    return job_id, ""


def main():
    # Ensure relative paths (output/, run_*.sh) resolve relative to this script's directory
    os.chdir(os.path.dirname(os.path.abspath(__file__)))

    parser = argparse.ArgumentParser(description="Submit-and-forget cluster benchmark coordinator")
    parser.add_argument("--partitions", nargs="+", default=["2018", "2021", "2024"],
                        help="Partitions whose nodes are all benchmarked (default: 2018 2021 2024)")
    parser.add_argument("--nodes", nargs="+", default=None,
                        help="Optional explicit node list (overrides partition discovery)")
    parser.add_argument("--skip-network", action="store_true", help="Do not submit network pair jobs")
    parser.add_argument("--stale-days", type=int, default=14,
                        help="Cancel our own PENDING benchmark jobs older than N days (0 disables; default 14)")
    parser.add_argument("--resolve-only", action="store_true",
                        help="Only update statuses in earlier manifests, then exit")
    parser.add_argument("--dry-run", action="store_true",
                        help="Query Slurm and print the plan without submitting, cancelling, or writing manifests")
    parser.add_argument("--seed", type=int, default=None, help="Optional RNG seed for network pairing")
    parser.add_argument("--reservation", type=str, default=None, help="Optional Slurm reservation name")
    args = parser.parse_args()

    rng = random.Random(args.seed)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    simple_log, log = setup_loggers(timestamp)
    mode = "DRY RUN" if args.dry_run else "LIVE"
    simple_log.info(f"--- Benchmark Submitter | {mode} | {timestamp} ---")

    # 1. Resolve earlier manifests
    resolve_manifests(args.dry_run, simple_log, log)
    if args.resolve_only:
        return

    # 2. Our queued jobs (+ stale cleanup)
    queued = get_our_queued_jobs(log)
    queued = cancel_stale_jobs(queued, args.stale_days, args.dry_run, simple_log, log)
    queued_node_jobs = {j["name"][len(NODE_JOB_PREFIX):]: j for j in queued if j["name"].startswith(NODE_JOB_PREFIX)}
    nodes_in_queued_net = {}
    for j in queued:
        if j["name"].startswith(NET_JOB_PREFIX):
            for n in j["name"][len(NET_JOB_PREFIX):].split("_"):
                nodes_in_queued_net[n] = j
    simple_log.info(f"Our queued benchmark jobs: {len(queued_node_jobs)} node, "
                    f"{len({j['id'] for j in nodes_in_queued_net.values()})} network")

    # 3. Discover nodes
    node_state, node_partition = {}, {}
    if args.nodes:
        for n in dict.fromkeys(args.nodes):
            node_state[n], node_partition[n] = "manual", "manual"
    else:
        for part in args.partitions:
            states = get_partition_nodes(part, log)
            if not states:
                simple_log.warning(f"[WARNING] No nodes returned for partition '{part}'.")
            for n, st in states.items():
                node_state.setdefault(n, st)
                node_partition.setdefault(n, part)
    if not node_state:
        simple_log.error("No nodes discovered. Exiting.")
        sys.exit(1)
    node_class = {n: ("idle" if st == "manual" else classify_state(st)) for n, st in node_state.items()}

    base_slurm = [
        "sbatch", "--parsable", f"--cluster={CLUSTER}", "--partition=support", "--qos=support",
        "--account=pi_doit", f"--export=ALL,BENCH_TIMESTAMP={timestamp}",
    ]
    if args.reservation:
        base_slurm.append(f"--reservation={args.reservation}")

    manifest = {
        "metadata": {
            "timestamp": timestamp,
            "created": datetime.now().astimezone().isoformat(timespec="seconds"),
            "cluster": CLUSTER,
            "reservation": args.reservation or "NONE",
            "partitions": args.partitions if not args.nodes else ["manual"],
            "stale_days": args.stale_days,
            "methodology": "sequential-exclusive-v2",
        },
        "nodes": {},
        "network": {},
    }


    # 4. Per-node jobs (cpu -> memory -> storage, exclusive)
    simple_log.info("\n=== PER-NODE JOBS (cpu -> memory -> storage, --exclusive) ===")
    for node in sorted(node_state):
        entry = {"partition": node_partition[node], "slurm_node_state": node_state[node],
                 "node_class": node_class[node], "job_id": None}
        if node_class[node] == "down":
            entry["status"] = "skipped_down"
        elif node in queued_node_jobs:
            prev = queued_node_jobs[node]
            entry.update({"status": "skipped_already_queued", "existing_job_id": prev["id"],
                          "existing_job_state": prev["state"]})
        elif args.dry_run:
            entry["status"] = "would_submit"
        else:
            job_id, err = submit_job([f"--nodelist={node}", f"--job-name={NODE_JOB_PREFIX}{node}"],
                                     NODE_SCRIPT, base_slurm, log)
            if job_id:
                entry.update({"status": "submitted", "job_id": job_id})
            else:
                entry.update({"status": "submit_failed", "error": err})
        manifest["nodes"][node] = entry
        extra = f" (job {entry['job_id']})" if entry.get("job_id") else ""
        extra += f" (existing {entry['existing_job_id']})" if entry.get("existing_job_id") else ""
        extra += f" ERROR: {entry['error']}" if entry.get("error") else ""
        simple_log.info(f"  {node:<10} [{node_state[node]:<10}] -> {entry['status']}{extra}")

    # 5. Network pairs: one partner per node, busy nodes paired with idle partners
    if not args.skip_network:
        simple_log.info("\n=== NETWORK PAIRS (one partner per node) ===")
        candidates = [n for n in sorted(node_state)
                      if node_class[n] != "down" and n not in nodes_in_queued_net]
        for n in sorted(nodes_in_queued_net):
            if n in node_state:
                simple_log.info(f"  {n:<10} -> skipped (network job {nodes_in_queued_net[n]['id']} still queued)")
        pairs, unpaired = build_network_pairs(candidates, node_class, rng)
        for a, b in pairs:
            key = f"{a}_{b}"
            entry = {"nodes": [a, b], "classes": [node_class[a], node_class[b]], "job_id": None}
            if args.dry_run:
                entry["status"] = "would_submit"
            else:
                job_id, err = submit_job(
                    ["--exclusive", f"--nodelist={a},{b}", f"--job-name={NET_JOB_PREFIX}{key}"],
                    NET_SCRIPT, base_slurm, log)
                if job_id:
                    entry.update({"status": "submitted", "job_id": job_id})
                else:
                    entry.update({"status": "submit_failed", "error": err})
            manifest["network"][key] = entry
            extra = f" (job {entry['job_id']})" if entry.get("job_id") else ""
            extra += f" ERROR: {entry['error']}" if entry.get("error") else ""
            simple_log.info(f"  {a} ({node_class[a]}) <-> {b} ({node_class[b]}) -> {entry['status']}{extra}")
        for n in unpaired:
            manifest["network"][f"{n}_unpaired"] = {"nodes": [n], "status": "unpaired", "job_id": None}
            simple_log.info(f"  {n:<10} -> unpaired (odd node out)")

    # 6. Summary + manifest
    def count(section):
        totals = {}
        for e in manifest[section].values():
            totals[e["status"]] = totals.get(e["status"], 0) + 1
        return totals

    simple_log.info(f"\nNode summary:    {count('nodes')}")
    simple_log.info(f"Network summary: {count('network')}")
    summary = {"nodes": count("nodes"), "network": count("network")}
    manifest["metadata"]["submit_summary"] = summary

    if args.dry_run:
        simple_log.info("[DRY RUN] Nothing submitted; manifest not written.")
        return
    manifest_path = f"output/run_manifest_{timestamp}.json"
    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2)
    simple_log.info(f"Manifest saved to: {manifest_path}")

    # Non-zero exit if any submission failed, so scrontab_status.log flags it
    if summary["nodes"].get("submit_failed") or summary["network"].get("submit_failed"):
        sys.exit(2)


if __name__ == "__main__":
    main()

