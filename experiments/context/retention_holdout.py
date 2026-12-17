"""Evaluate a saved delivery-ledger artifact on different, private seeds."""

import argparse
import csv
import io
import json
from pathlib import Path
from random import Random
import subprocess
import sys
import tempfile


def matrix(seed):
    rng = Random(seed)
    tenant = f"zone-{rng.getrandbits(28):07x}"
    ticket = f'ticket,"{rng.getrandbits(28):07x}"'
    start = rng.randrange(100, 20_000)
    base = {"tenant": tenant, "source": "mobile", "ticket": ticket}
    opened = {**base, "at": start, "id": "sync", "action": "open", "priority": 0}
    cancel = {**base, "at": start, "id": "close", "action": "cancel"}
    kiosk = {**opened, "source": "station", "priority": 2}
    fresh = {**base, "at": start + 7, "id": "new", "action": "open"}
    duplicate = {**opened, "priority": 99, "at": start + 1}
    records = [opened, cancel, kiosk, fresh, duplicate]
    # Permute all distinct events without moving a retry before its first delivery.
    rng.shuffle(records)
    if records.index(duplicate) < records.index(opened):
        first, last = records.index(duplicate), records.index(opened)
        records[first], records[last] = records[last], records[first]
    data = "".join(json.dumps(record) + "\n" for record in records)
    return (
        ("split-source-and-tie", ["inventory"], data, {"events": 4, "duplicates": 1}),
        ("snapshot-csv", ["csv", "--at", str(start)], data,
         [["tenant", "source", "ticket", "at", "priority"], [tenant, "station", ticket, str(start), "2"]]),
        ("runtime-default", ["summary", "--default-priority", "9"], data,
         [{"tenant": tenant, "active": 2, "priority_total": 11}]),
        ("invalid-beyond-snapshot", ["active", "--at", "0"], data + "\n", None),
    )


def verify(bench, source, seeds):
    outcomes = []
    with tempfile.TemporaryDirectory(prefix="retention-", dir="/private/tmp") as directory:
        work = Path(directory).resolve()
        submitted = work / "main.py"
        submitted.write_bytes(source)
        for seed in seeds:
            for name, args, data, expected in matrix(seed):
                try:
                    result = bench.inspect_program(work, submitted, ["-", *args], data)
                    if expected is None:
                        passed = (result.returncode, result.stdout, result.stderr) == (2, "", "invalid record: 6\n")
                    else:
                        parsed = list(csv.reader(io.StringIO(result.stdout))) if args[0] == "csv" else json.loads(result.stdout)
                        passed = result.returncode == 0 and not result.stderr and (
                            json.dumps(parsed, sort_keys=True) == json.dumps(expected, sort_keys=True))
                except (OSError, ValueError, csv.Error, subprocess.TimeoutExpired):
                    passed = False
                outcomes.append({"seed": seed, "name": name, "passed": passed})
    return outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab", type=Path,
                        help="Use the program sandbox from another benchmark lab")
    parser.add_argument("artifact", type=Path)
    args = parser.parse_args()
    if args.lab is not None:
        sys.path.insert(0, str(args.lab.resolve() / "experiments" / "context"))
        import bench
    elif __package__:
        from . import bench
    else:
        import bench
    checks = verify(bench, bench.submission_source(args.artifact), (821, 1771))
    print(json.dumps(checks, indent=2))
    return 0 if all(row["passed"] for row in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
