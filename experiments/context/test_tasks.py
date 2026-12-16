import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tasks import TASKS


REFERENCES = {
    "ledger-report": r'''
import argparse
import csv
import re
import sys
from collections import defaultdict

parser = argparse.ArgumentParser()
parser.add_argument("--min-cents", type=int)
options = parser.parse_args()
totals = defaultdict(int)
try:
    rows = csv.reader(sys.stdin, strict=True)
    if next(rows, None) != ["team", "cents"]:
        raise ValueError
    for team, cents in rows:
        if not team or not re.fullmatch(r"[+-]?[0-9]+", cents):
            raise ValueError
        totals[team] += int(cents)
except (ValueError, csv.Error):
    print("invalid ledger", file=sys.stderr)
    sys.exit(2)
writer = csv.writer(sys.stdout, lineterminator="\n")
writer.writerow(["team", "cents"])
for team, total in sorted(totals.items(), key=lambda pair: (-pair[1], pair[0])):
    if options.min_cents is None or total >= options.min_cents:
        writer.writerow([team, total])
''',
    "merge-windows": '''
import argparse
import json
import sys

parser = argparse.ArgumentParser()
parser.add_argument("--gap", type=int, default=0)
options = parser.parse_args()
try:
    windows = json.load(sys.stdin)
    if not isinstance(windows, list):
        raise ValueError
    for item in windows:
        if not isinstance(item, list):
            raise ValueError
        start, end = item
        if type(start) is not int or type(end) is not int or start >= end:
            raise ValueError
except ValueError:
    print("invalid windows", file=sys.stderr)
    sys.exit(2)
merged = []
for start, end in sorted(windows):
    if merged and start - merged[-1][1] <= options.gap:
        merged[-1][1] = max(merged[-1][1], end)
    else:
        merged.append([start, end])
print(json.dumps(merged, separators=(",", ":")))
''',
    "resolve-env": r'''
import argparse
import re
import sys

parser = argparse.ArgumentParser()
parser.add_argument("--get")
options = parser.parse_args()
name_pattern = r"[A-Z_][A-Z0-9_]*"
token = re.compile(r"\$\{(" + name_pattern + r")\}")
values = {}
resolved = {}
active = set()

def resolve(name):
    if name in active:
        raise ValueError
    if name not in resolved:
        active.add(name)
        resolved[name] = token.sub(lambda match: resolve(match[1]), values[name])
        active.remove(name)
    return resolved[name]

try:
    for line in sys.stdin.read().split("\n"):
        if not line or line.startswith("#"):
            continue
        name, value = line.split("=", 1)
        if not re.fullmatch(name_pattern, name):
            raise ValueError
        values[name] = value
    for name in values:
        resolve(name)
    if options.get is not None:
        print(resolved[options.get])
    else:
        for name in sorted(values):
            print(f"{name}={resolved[name]}")
except (ValueError, KeyError):
    print("invalid config", file=sys.stderr)
    sys.exit(2)
''',
    "route-events": r'''
import json
from collections import Counter


def summarize(lines):
    latest = {}
    for line in lines:
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            raise ValueError
        for field in ("id", "team", "status", "code"):
            value = row.get(field)
            if not isinstance(value, str) or not value or any(c.isspace() for c in value):
                raise ValueError
        count = row.get("count")
        if row["status"] not in ("triggered", "cleared") or type(count) is not int or count <= 0:
            raise ValueError
        latest[row["id"]] = row
    totals = Counter()
    for event in latest.values():
        if event["status"] == "triggered":
            count = event["count"]
            page = event["code"] == "power" or (event["code"] == "disk" and count >= 3)
            totals["page" if page else "queue", event["team"]] += count
    return [f"{route}\t{team}\t{count}" for (route, team), count in sorted(totals.items())]
''',
}


class CheckTests(unittest.TestCase):
    def test_reference_implementations_pass(self):
        self.assertEqual(TASKS.keys(), REFERENCES.keys())
        for slug, task in TASKS.items():
            with self.subTest(slug=slug), tempfile.TemporaryDirectory() as directory:
                workspace = Path(directory)
                files = task.get("files", {})
                for name, contents in files.items():
                    (workspace / name).write_text(contents, encoding="utf-8")
                reference = REFERENCES[slug]
                if "main.py" in files:
                    imports, implementation = files["main.py"].split("\n\ndef summarize(", 1)
                    _, entry_point = implementation.split("\n\ndef main():", 1)
                    reference = imports + "\n" + reference + "\n\ndef main():" + entry_point
                (workspace / "main.py").write_text(reference, encoding="utf-8")

                def run(argv, stdin):
                    return subprocess.run(
                        [sys.executable, "main.py", *argv],
                        cwd=workspace,
                        input=stdin,
                        capture_output=True,
                        text=True,
                        timeout=3,
                    )

                results = task["check"](run)
                self.assertTrue(results)
                self.assertEqual(len(results), len({result["name"] for result in results}))
                self.assertEqual([], [result for result in results if not result["passed"]])
                self.assertTrue(all(result["error"] == "" for result in results))

    def test_bad_exit_stdout_and_stderr_all_reported(self):
        def run(argv, stdin):
            return subprocess.CompletedProcess(argv, 9, "x" * 1_000, "extra")

        results = TASKS["ledger-report"]["check"](run)
        self.assertTrue(all(not result["passed"] for result in results))
        error = results[0]["error"]
        for attribute in ("returncode", "stdout", "stderr"):
            self.assertIn(attribute, error)
        self.assertIn("1000 characters total", error)
        self.assertLess(len(error), 500)

    def test_runner_exception_does_not_stop_remaining_cases(self):
        count = 0

        def run(argv, stdin):
            nonlocal count
            count += 1
            if count == 1:
                raise subprocess.TimeoutExpired("main.py", 1)
            return subprocess.CompletedProcess(argv, 0, "", "")

        results = TASKS["resolve-env"]["check"](run)
        self.assertEqual(count, len(results))
        self.assertIn("TimeoutExpired", results[0]["error"])
        self.assertTrue(next(result for result in results if result["name"] == "empty")["passed"])


if __name__ == "__main__":
    unittest.main()
