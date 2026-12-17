#!/usr/bin/env python3
"""Measure repository maintenance or a bounded Chromium feedback loop."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

import endurance_run
import run
from quality import budget_seconds, measure_quality

OUTPUT = run.PROJECT / ".state" / "practice"
AUTO_PROFILES = {"auto": "classic", "adaptive-auto": "adaptive"}
HARNESSES = (*run.HARNESS_PROFILES, *AUTO_PROFILES)
MAINTENANCE_PI_TIMEOUT = 120
RETRY_RESERVE = 15
MIN_RETRY_TIMEOUT = 30

DRIVER = """
from pathlib import Path
import sys
local, tunnel, harness, effort, seed, output, suite, attempt, label, group, pi_timeout = sys.argv[1:]
sys.path[:0] = [str(Path.cwd()), local]
import run
from practice_run import AUTO_PROFILES, save_attempt
result, products = run.measure(tunnel, AUTO_PROFILES.get(harness, harness), "dev", effort,
                               auto_check=harness in AUTO_PROFILES, pi_timeout=int(pi_timeout))
source = Path("dev_tasks.py").read_bytes()
save_attempt(result, products, int(seed), Path(output), suite, int(attempt), label, group, source)
"""


def revalidate_feedback(result, products, seed):
    from bridge import EXPECTED_CHECKS
    from browser_run import evaluate
    from browser_workload import verify_patches

    def verify(payload, fixture_seed):
        checks = verify_patches(payload, fixture_seed)
        if len(checks) != len(EXPECTED_CHECKS) or {check["name"] for check in checks} != EXPECTED_CHECKS:
            raise ValueError("The final browser check set was incomplete.")
        return checks

    evaluate(result, products, seed, verify)


def revalidate_maintenance(result, products, tasks):
    for task in result["tasks"]:
        check_source = tasks[task["id"]].get("check_source")
        if not check_source:
            continue
        source = products.get(task["id"], {}).get("main.py", b"").decode("utf-8")
        verified = check_source(source)
        prior = {check["name"]: check for check in task["checks"]}
        for check in verified:
            name = check["name"]
            if name not in prior or prior[name]["passed"]:
                prior[name] = check
        task["checks"] = list(prior.values())
        task["passed"] = (task["passed"] and bool(verified)
                          and all(check["passed"] for check in task["checks"]))


def save_attempt(result, products, seed, output, suite, attempt, label, group, source):
    from series import classify
    if suite == "feedback":
        revalidate_feedback(result, products, seed)
    elif suite == "maintenance":
        from dev_tasks import TASKS
        revalidate_maintenance(result, products, TASKS)
    result["settings"]["workload_sha256"] = sha256(source).hexdigest()
    result["harness"] = label
    result["practice_group"] = group
    result["attempt"] = attempt
    folder = "history" if any(t["metrics"]["turns"] for t in result["tasks"]) else "failed"
    stored = run._save_result(result, output / folder,
                              output / "report.html" if folder == "history" else None, products)
    print(f"Saved {stored.name} ({classify(result)}).", flush=True)
    (Path.cwd() / "receipt").write_text(str(stored), encoding="utf-8")


def source_for(suite, seed):
    if suite == "maintenance":
        source = (run.ROOT / "maintenance.py").read_text(encoding="utf-8")
        return source + f"\nTASKS = tasks_for_seed({seed})\n"
    if suite == "feedback":
        from feedback import initial_source
        return initial_source(seed)
    if suite == "endurance":
        source = (run.ROOT / "endurance.py").read_text(encoding="utf-8")
        return source + f"\nTASKS = tasks_for_seed({seed})\n"
    raise ValueError("Unsupported workload")


def summarize(attempts):
    tasks = [task for attempt in attempts for task in attempt["tasks"]]
    metrics = ("seconds", "input", "output", "cache_read", "cache_write", "total_tokens",
               "tool_calls", "tool_errors", "turns", "refusals", "errors", "timeouts")
    totals = {key: sum(t["metrics"][key] for t in tasks) for key in metrics}
    totals.update({key: sum(t["metrics"].get(key, 0) for t in tasks)
                   for key in ("auto_checks", "auto_stops")})
    for key in ("projection_calls", "projection_changes"):
        if any(key in task["metrics"] for task in tasks):
            totals[key] = sum(task["metrics"].get(key, 0) for task in tasks)
    totals["max_input_tokens"] = max(t["metrics"]["max_input_tokens"] for t in tasks)
    return {"ids": [a["id"] for a in attempts], "metrics": totals,
            "first_pass": all(t["passed"] for t in attempts[0]["tasks"]),
            "passed": all(t["passed"] for t in attempts[-1]["tasks"])}


def execute(args, output, label, prepare=None):
    group = uuid.uuid4().hex
    attempts = []
    start = time.monotonic()
    source = source_for(args.suite, args.seed)
    budget = budget_seconds(args.suite)
    for attempt in (1, 2):
        pi_timeout = MAINTENANCE_PI_TIMEOUT if args.suite == "maintenance" else run.MAX_PI_TIMEOUT
        if attempt == 2:
            remaining = int(budget - (time.monotonic() - start) - RETRY_RESERVE)
            if remaining < MIN_RETRY_TIMEOUT:
                break
            pi_timeout = min(pi_timeout, remaining)
        with tempfile.TemporaryDirectory(prefix="pi-practice-") as temp:
            project = Path(temp)
            profile = AUTO_PROFILES.get(args.harness, args.harness)
            root = endurance_run.stage(project, args.seed, profile)
            shutil.copyfile(run.ROOT / "bridge.py", root / "bridge.py")
            if prepare:
                prepare(project)
            (root / "dev_tasks.py").write_text(source, encoding="utf-8")
            subprocess.run([sys.executable, "-IB", "-c", DRIVER, str(run.ROOT), args.tunnel,
                            args.harness, args.effort, str(args.seed), str(output), args.suite,
                            str(attempt), label, group, str(pi_timeout)], cwd=root, check=True)
            stored = Path((root / "receipt").read_text(encoding="utf-8"))
            result = json.loads(stored.read_text(encoding="utf-8"))
        attempts.append(result)
        task = result["tasks"][0]
        if (args.suite != "feedback" or attempt == 2 or task["passed"]
                or not result.get("browser_verified") or not task.get("main_py_sha256")):
            break
        if getattr(args, "deadline", None) and time.time() + budget > args.deadline:
            print("Repair omitted because of the measurement deadline.", flush=True)
            break
        artifact = output / "artifacts" / result["id"] / "browser-report" / "main.py"
        main = artifact.read_bytes()
        if sha256(main).hexdigest() != task["main_py_sha256"]:
            raise ValueError("Submission changed after verification")
        from feedback import repair_source
        source = repair_source(args.seed, main.decode("utf-8"), task["checks"])
    summary = summarize(attempts)
    summary.update(harness=label, seed=args.seed, suite=args.suite,
                   elapsed_seconds=round(time.monotonic() - start, 3))
    measure_quality(summary, attempts)
    folder = output / "groups"
    folder.mkdir(exist_ok=True, parents=True)
    (folder / (group + ".json")).write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary), flush=True)
    return 0 if summary["accepted"] == summary["n_tasks"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tunnel", required=True)
    parser.add_argument("--suite", choices=("maintenance", "feedback", "endurance"), required=True)
    parser.add_argument("--harness", choices=HARNESSES, default=run.DEFAULT_DEV_PROFILE)
    parser.add_argument("--effort", choices=("low", "high"), default="low")
    parser.add_argument("--seed", type=int, choices=range(100), metavar="0..99", default=0)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    if not run.IDENTIFIER.fullmatch(args.tunnel):
        parser.error("Invalid tunnel name.")
    output = args.output.resolve()
    status = execute(args, output, args.harness)
    import quality_report
    quality_report.main(["--data", str(output)])
    return status


if __name__ == "__main__":
    sys.exit(main())
