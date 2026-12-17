"""Recheck one long-task artifact with fresh, unpublished stdin fixtures."""

import argparse
import json
from pathlib import Path
from random import SystemRandom
import subprocess
import tempfile

import bench
from long_workload import compare, parser_cases


def verify(source, rng=None):
    rng = SystemRandom() if rng is None else rng
    with tempfile.TemporaryDirectory(prefix="pi-long-holdout-", dir="/private/tmp") as directory:
        work = Path(directory).resolve()
        script = work / "main.py"
        script.write_bytes(source)

        def run(argv, stdin):
            try:
                return bench.inspect_program(work, script, argv, stdin)
            except subprocess.TimeoutExpired:
                return subprocess.CompletedProcess(argv, 124, "", "Program timed out.")

        return compare(run, parser_cases(rng))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path, help="Path to the recorded main.py")
    args = parser.parse_args()
    checks = verify(bench.submission_source(args.artifact))
    print(json.dumps(checks, indent=2))
    return 0 if all(item["passed"] for item in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
