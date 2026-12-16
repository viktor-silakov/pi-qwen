import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from dev_tasks import TASKS


REFERENCES = {
    "duplicate-files": r'''
import argparse
import collections
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("root", type=Path)
parser.add_argument("--min-size", type=int, default=0)
options = parser.parse_args()
if not options.root.is_dir():
    parser.exit(2, "invalid directory\n")
duplicates = collections.defaultdict(list)
for path in options.root.rglob("*"):
    if path.is_symlink() or not path.is_file():
        continue
    contents = path.read_bytes()
    if len(contents) >= options.min_size:
        duplicates[contents].append(path.relative_to(options.root).as_posix())
groups = [{"bytes": len(contents), "paths": sorted(paths)}
          for contents, paths in duplicates.items() if len(paths) >= 2]
groups.sort(key=lambda group: (-group["bytes"], group["paths"][0]))
print(json.dumps(groups, separators=(",", ":"), sort_keys=True))
''',
    "playwright-failures": r'''
import argparse
import json
from pathlib import Path
import sys


def collect(suite):
    for spec in suite.get("specs", []):
        for test in spec["tests"]:
            if test["status"] != "unexpected" or not test["results"]:
                continue
            result = test["results"][-1]
            candidates = [error.get("message", "") for error in result.get("errors", [])]
            candidates.append(result.get("error", {}).get("message", ""))
            message = next((" ".join(candidate.split()) for candidate in candidates if candidate.strip()), "")
            yield {"file": spec["file"], "line": spec["line"], "title": spec["title"],
                   "project": test["projectName"], "status": result["status"], "message": message}
    for child in suite.get("suites", []):
        yield from collect(child)


parser = argparse.ArgumentParser()
parser.add_argument("path", nargs="?", default="-")
options = parser.parse_args()
try:
    source = sys.stdin.read() if options.path == "-" else Path(options.path).read_text(encoding="utf-8")
    report = json.loads(source)
    if not isinstance(report, dict) or not isinstance(report.get("suites"), list):
        raise ValueError
except (ValueError, OSError):
    parser.exit(2, "invalid report\n")
rows = [row for suite in report["suites"] for row in collect(suite)]
rows.sort(key=lambda row: tuple(row[key] for key in ("file", "line", "title", "project", "status", "message")))
print(json.dumps(rows, ensure_ascii=False, separators=(",", ":"), sort_keys=True))
''',
    "access-triage": r'''
import argparse
from collections import defaultdict
from contextlib import nullcontext
import json
import re
import sys


def read_record(line):
    record = json.loads(line)
    if not isinstance(record, dict):
        raise ValueError
    method, target = record.get("method"), record.get("target")
    status, size, time = (record.get(key) for key in ("status", "bytes", "duration_ms"))
    if (not isinstance(method, str) or not re.fullmatch("[A-Z]+", method)
            or not isinstance(target, str) or not target.startswith("/")
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in target)
            or type(status) is not int or not 100 <= status <= 599
            or type(size) is not int or size < 0 or type(time) is not int or time < 0):
        raise ValueError
    return method, target, status, size, time


def redacted_route(target):
    path = re.split(r"[?#]", target, maxsplit=1)[0]
    sensitive = re.compile(r"[0-9]+|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
    return "/".join(":id" if sensitive.fullmatch(part) else part for part in path.split("/"))


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("expected nonnegative integer")
    return number


parser = argparse.ArgumentParser()
parser.add_argument("path", nargs="?", default="-")
parser.add_argument("--method", action="append")
parser.add_argument("--min-status", type=nonnegative, default=100)
parser.add_argument("--min-ms", type=nonnegative, default=0)
parser.add_argument("--format", choices=("summary", "routes"), default="summary")
parser.add_argument("--top", type=nonnegative, default=10)
options = parser.parse_args()
summary = {"accepted": 0, "bad_lines": 0, "bytes": 0, "errors": 0}
routes = defaultdict(list)
try:
    with (nullcontext(sys.stdin) if options.path == "-" else open(options.path, encoding="utf-8")) as source:
        for line in source:
            if not line.strip():
                continue
            try:
                method, target, status, size, time = read_record(line)
            except ValueError:
                summary["bad_lines"] += 1
                continue
            if status < options.min_status or time < options.min_ms:
                continue
            if options.method and method not in options.method:
                continue
            summary["accepted"] += 1
            summary["bytes"] += size
            summary["errors"] += status >= 500
            if options.format == "routes":
                routes[redacted_route(target)].append((time, status))
except (OSError, UnicodeError):
    parser.exit(2, "invalid input\n")
if options.format == "summary":
    print(json.dumps(summary, separators=(",", ":"), sort_keys=True))
else:
    print("route\trequests\terrors\tp95_ms")
    for route, records in sorted(routes.items(), key=lambda item: (-len(item[1]), item[0]))[:options.top]:
        count = len(records)
        p95 = sorted(records)[(95 * count + 99) // 100 - 1][0]
        errors = sum(status >= 500 for _, status in records)
        print(route, count, errors, p95, sep="\t")
''',
}


def stage(task, workspace):
    for relative, content in task["files"].items():
        destination = workspace / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")


def execute(workspace, argv, stdin=""):
    return subprocess.run(
        [sys.executable, *argv],
        cwd=workspace,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=12,
    )


class DevelopmentTaskTests(unittest.TestCase):
    def test_references_pass_visible_and_hidden_checks(self):
        self.assertEqual(TASKS.keys(), REFERENCES.keys())
        for name, task in TASKS.items():
            with self.subTest(task=name), tempfile.TemporaryDirectory() as temporary:
                workspace = Path(temporary)
                stage(task, workspace)
                (workspace / "main.py").write_text(REFERENCES[name], encoding="utf-8")
                visible = execute(workspace, ["-m", "unittest", "-v"])
                self.assertEqual(visible.returncode, 0, visible.stderr)
                self.assertIn("test_", visible.stderr)
                results = task["check"](lambda argv, stdin: execute(workspace, ["main.py", *argv], stdin))
                self.assertGreaterEqual(len(results), 6)
                self.assertEqual(len(results), len({result["name"] for result in results}))
                self.assertEqual([], [result for result in results if not result["passed"]])
                self.assertTrue(all((workspace / name).is_file() for name in task["artifacts"]))

    def test_access_starter_reproduces_the_first_stage_bug(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            task = TASKS["access-triage"]
            stage(task, workspace)
            starter = execute(workspace, ["-m", "unittest", "-v", "test_acceptance.PhaseOne"])
            self.assertNotEqual(starter.returncode, 0)
            self.assertIn("test_recover_from_bad_records", starter.stderr)
            self.assertEqual(len(task["followups"]), 2)

    def test_fixture_paths_and_edit_allowlists(self):
        for name, task in TASKS.items():
            with self.subTest(task=name):
                self.assertEqual(task["writable"], ["main.py"])
                for path in task["files"]:
                    self.assertTrue(path.isascii())
                    self.assertFalse(Path(path).is_absolute())
                    self.assertNotIn("..", Path(path).parts)
                self.assertEqual(task["artifacts"][0], "main.py")
                self.assertTrue(set(task["artifacts"][1:]) <= task["files"].keys())


if __name__ == "__main__":
    unittest.main()
