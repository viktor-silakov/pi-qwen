#!/usr/bin/env python3
"""Run a seeded endurance measurement with an isolated copy of the benchmark."""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from run import DEFAULT_DEV_PROFILE, HARNESS_PROFILES, PROJECTION_MODULES, WORKING_CONTEXT


ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parents[1]
OUTPUT = PROJECT / ".state" / "endurance"
ENGINE_FILES = ("bench.py", "run.py", "report.py", "series.py", "tasks.py")
STATE_FILES = ("step-state.ts", "step-context.mjs")
DRIVER = """
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
import run
from series import classify

tunnel, harness, effort, output = sys.argv[1:]
if not run.IDENTIFIER.fullmatch(tunnel):
    sys.exit("Invalid VS Term tunnel name.")
output = Path(output)
try:
    result, products = run.measure_profile(tunnel, harness, "dev", effort)
    if all(task["metrics"]["turns"] == 0 for task in result["tasks"]):
        stored = run._save_result(result, output / "failed")
        sys.exit(f"No model responses. Saved {stored.name} in endurance/failed.")
    stored = run._save_result(result, output / "history", output / "report.html", products)
except run.RunError as error:
    sys.exit(str(error))
except (OSError, ValueError):
    sys.exit("Could not complete or save the endurance measurement.")
print(f"Saved endurance run {stored.name} ({classify(result)}).")
"""


def stage(project, seed, harness):
    # Mirror the project layout that run.py uses to resolve its extensions.
    root = project / "experiments" / "context"
    root.mkdir(parents=True)
    for name in ENGINE_FILES:
        shutil.copyfile(ROOT / name, root / name)
    task_source = (ROOT / "endurance.py").read_text(encoding="utf-8")
    (root / "dev_tasks.py").write_text(task_source + f"\nTASKS = tasks_for_seed({seed})\n", encoding="utf-8")
    if harness in ("state", "guided"):
        for name in STATE_FILES:
            shutil.copyfile(PROJECT / name, project / name)
    if harness == "guided":
        shutil.copyfile(ROOT / "guided.ts", root / "guided.ts")
    if harness == DEFAULT_DEV_PROFILE:
        harness = "adaptive"
        shutil.copyfile(ROOT / "bridge.py", root / "bridge.py")
    module = PROJECTION_MODULES.get(harness)
    if module:
        for name in {WORKING_CONTEXT, module}:
            shutil.copyfile(PROJECT / name, project / name)
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tunnel", required=True, help="VS Term tunnel name")
    parser.add_argument("--seed", type=int, default=0, help="fixture seed from 0 through 99")
    parser.add_argument("--effort", choices=("low", "high"), default="low")
    parser.add_argument("--harness", choices=(*HARNESS_PROFILES, DEFAULT_DEV_PROFILE), default=DEFAULT_DEV_PROFILE)
    options = parser.parse_args()
    if not 0 <= options.seed <= 99:
        parser.error("--seed must be between 0 and 99")
    try:
        with tempfile.TemporaryDirectory(prefix="pi-qwen-endurance-") as temporary:
            staged = stage(Path(temporary), options.seed, options.harness)
            completed = subprocess.run(
                [sys.executable, "-IB", "-c", DRIVER, options.tunnel, options.harness, options.effort, str(OUTPUT)],
                cwd=staged,
            )
    except OSError:
        parser.exit(1, "Could not stage or start the endurance measurement.\n")
    return completed.returncode


if __name__ == "__main__":
    sys.exit(main())
