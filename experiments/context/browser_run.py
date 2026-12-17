#!/usr/bin/env python3
"""Measure development against the report source and check the result in Chromium."""

import argparse
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import subprocess

import endurance_run
import run
from series import classify

OUTPUT = run.PROJECT / ".state" / "browser"


def evaluate(result, products, seed, verify):
    task, = result["tasks"]
    files = products.get("browser-report", {})
    checks = []
    if task["passed"] and {"main.py", "browser-patches.json"} <= files.keys():
        try:
            checks = verify(files["browser-patches.json"].decode("utf-8"), seed)
            if (not isinstance(checks, list) or not all(
                isinstance(c, dict) and isinstance(c.get("name"), str)
                and run.IDENTIFIER.fullmatch(c["name"]) and type(c.get("passed")) is bool
                for c in checks
            ) or len({c["name"] for c in checks}) != len(checks)):
                checks = []
        except Exception as exc:
            checks = []
            print("Browser verification failed:", type(exc).__name__, file=sys.stderr)
    completed = bool(checks)
    if not completed:
        checks = [{"name": "browser-verification", "passed": False}]
    for check in checks:
        passed = check["passed"] is True
        task["checks"].append({"name": check["name"], "passed": passed,
                               "error": "" if passed else "Browser check failed."})
    task["passed"] = task["passed"] and completed and all(c["passed"] for c in task["checks"])
    inputs = task.get("context_metrics", {}).get("input_by_turn", [])
    first = inputs[0] if inputs else 0
    task["metrics"]["first_input_tokens"] = first
    result["browser_verified"] = completed
    return first


def main():
    import browser_workload

    if not __debug__:
        sys.exit("Browser checks require Python assertions.")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tunnel", required=True)
    parser.add_argument("--harness", choices=("classic", "working", "working-v2", "adaptive", run.DEFAULT_DEV_PROFILE),
                        default=run.DEFAULT_DEV_PROFILE)
    parser.add_argument("--effort", choices=("low", "high"), default="low")
    parser.add_argument("--seed", type=int, choices=range(100), metavar="0..99", default=0)
    args = parser.parse_args()
    if not run.IDENTIFIER.fullmatch(args.tunnel):
        parser.error("Invalid tunnel name.")
    source = browser_workload.task_source(args.seed)
    with tempfile.TemporaryDirectory(prefix="pi-browser-") as temp:
        root = endurance_run.stage(Path(temp), args.seed, args.harness)
        descriptor = root / "dev_tasks.py"
        descriptor.write_text(source, encoding="utf-8")
        # Resolve the staged run.py and dev_tasks.py before importing the
        # trusted local verifier. No Python from the model is imported here.
        command = [sys.executable, "-IB", "-c", DRIVER, str(run.ROOT), args.tunnel,
                   args.harness, args.effort, str(args.seed), str(OUTPUT)]
        return subprocess.run(command, cwd=root).returncode


DRIVER = """
from pathlib import Path
import sys
root, tunnel, harness, effort, seed, output = sys.argv[1:]
sys.path[:0] = [str(Path.cwd()), root]
import run
import browser_workload
from browser_run import finish
result, products = run.measure_profile(tunnel, harness, "dev", effort)
source = Path("dev_tasks.py").read_text(encoding="utf-8")
sys.exit(finish(result, products, int(seed), source, browser_workload.verify_patches, Path(output)))
"""


def finish(result, products, seed, source, verify, output):
    result["settings"]["workload_sha256"] = sha256(source.encode()).hexdigest()
    first = evaluate(result, products, seed, verify)
    eligible = 100_000 <= first <= 300_000
    result["context_target_met"] = eligible
    destination = "history" if first else "failed"
    stored = run._save_result(result, output / destination,
                              output / "report.html" if first else None, products)
    print(f"Saved {stored.name} ({classify(result)}), first input {first}, "
          f"browser checks completed {result['browser_verified']}.")
    return 0 if eligible and result["tasks"][0]["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
