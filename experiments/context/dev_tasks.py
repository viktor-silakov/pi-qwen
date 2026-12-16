"""Offline development tasks with runnable samples and separate verifier cases."""

import json
from typing import TypedDict

from tasks import Case, RequiredTask, Run, Result, _check


class DevelopmentTask(RequiredTask, total=False):
    files: dict[str, str]
    artifacts: list[str]
    writable: list[str]
    stage_prompt: str
    followups: list[str]


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n"


def _acceptance(classes):
    lines = [
        '"""Run with python3 -m unittest -v."""',
        "import subprocess",
        "import sys",
        "import unittest",
        "",
    ]
    for class_name, cases in classes.items():
        lines.extend((f"class {class_name}(unittest.TestCase):",))
        for case in cases:
            lines.extend((
                f"    def test_{case.name}(self):",
                f"        argv = {list(case.argv)!r}",
                f"        stdin = {case.stdin!r}",
                "        result = subprocess.run(",
                '            [sys.executable, "main.py", *argv], input=stdin,',
                "            capture_output=True, text=True, timeout=5,",
                "        )",
                f"        self.assertEqual(result.returncode, {case.returncode!r}, result.stderr)",
                f"        self.assertEqual(result.stdout, {case.stdout!r})",
                f"        self.assertEqual(result.stderr, {case.stderr!r})",
                "",
            ))
    return "\n".join(lines) + "\n"


def _fixtures(docs, samples, checks):
    return {**docs, **samples, "test_acceptance.py": _acceptance(checks)}


def _artifacts(samples):
    return ["main.py", "test_acceptance.py", *samples]


def _verify(run, visible, hidden):
    acceptance = tuple(case for cases in visible.values() for case in cases)
    return _check(run, acceptance + hidden)


_COMMON = """Build an offline Python 3 CLI using only the standard library. Write main.py only.
Read the provided workflow or acceptance document and use the provided samples.
Run each requested Bash command by itself, without command chaining or redirection.
Keep the fixtures and acceptance tests intact.
"""

_DUPLICATE_SAMPLES = {
    "samples/inbox/copy.txt": "hello\n",
    "samples/inbox/notes.txt": "world\n",
    "samples/inbox/sub/copy.txt": "hello\n",
    "samples/inbox/sub/empty.txt": "",
    "samples/inbox/empty.txt": "",
    "samples/inbox/another.txt": "hello\n",
}
_DUPLICATE_GROUPS = [
    {"bytes": 6, "paths": ["another.txt", "copy.txt", "sub/copy.txt"]},
    {"bytes": 0, "paths": ["empty.txt", "sub/empty.txt"]},
]
_DUPLICATE_VISIBLE = {
    "Acceptance": (
        Case("inventory", "", _json(_DUPLICATE_GROUPS), ("samples/inbox",)),
        Case("skip_empty", "", _json(_DUPLICATE_GROUPS[:1]), ("samples/inbox", "--min-size", "1")),
    ),
}


def _check_duplicates(run: Run) -> list[Result]:
    return _verify(run, _DUPLICATE_VISIBLE, (
        Case("inclusive_size_limit", "", _json(_DUPLICATE_GROUPS[:1]), ("samples/inbox", "--min-size", "6")),
        Case("above_size_limit", "", "[]\n", ("samples/inbox", "--min-size", "7")),
        Case("unique_subdirectory", "", "[]\n", ("samples/inbox/sub",)),
        Case("all_sizes_under_parent", "", _json([
            {"bytes": 6, "paths": ["inbox/another.txt", "inbox/copy.txt", "inbox/sub/copy.txt"]},
            {"bytes": 0, "paths": ["inbox/empty.txt", "inbox/sub/empty.txt"]},
        ]), ("samples",)),
        Case("missing_root", "", argv=("samples/absent",), returncode=2, stderr="invalid directory\n"),
        Case("file_instead_of_root", "", argv=("samples/inbox/copy.txt",), returncode=2, stderr="invalid directory\n"),
    ))


_DUPLICATE_DOC = """# Duplicate file inventory

Implement python3 main.py ROOT [--min-size N]. Walk ROOT recursively, consider
regular files including empty ones, and skip symbolic links to files and folders.
Group by identical byte contents, even when names differ. Include groups with
at least two files whose size in bytes is at least N (default 0).
Do not modify anything under ROOT.

Print a JSON array of objects with keys bytes (one member's size) and paths
(the sorted POSIX paths relative to ROOT). Order groups by descending bytes
then by the first relative path ascending. Use compact JSON with keys sorted,
Unicode characters preserved, and one final newline. If there are no repeated
contents, print [] and a newline. A nonexistent ROOT or ROOT that is not a
directory produces stderr "invalid directory" plus a newline, exit 2 and empty
stdout. Successful runs have empty stderr.

Run python3 main.py samples/inbox and python3 -m unittest -v as separate commands.
"""


def _pw_result(status, *messages, **extras):
    return {"status": status, "duration": 18, "retry": 0, "errors": [
        {"message": message} for message in messages
    ], **extras}


def _pw_test(project, status, *results):
    return {"projectName": project, "status": status, "expectedStatus": "passed", "results": list(results)}


def _pw_spec(file, line, title, *tests):
    return {"title": title, "ok": all(test["status"] != "unexpected" for test in tests),
            "file": file, "line": line, "column": 3, "tests": list(tests)}


_PW_SAMPLE = {
    "config": {"workers": 2},
    "suites": [
        {"title": "shop.spec.ts", "file": "shop.spec.ts", "specs": [],
         "suites": [
             {"title": "checkout", "specs": [
                 _pw_spec("shop.spec.ts", 19, "saves cart",
                          _pw_test("chromium", "expected", _pw_result("passed")),
                          _pw_test("webkit", "unexpected", _pw_result("failed", "first attempt"),
                                   _pw_result("timedOut", "  Waiting for cart\n    timed out.  "))),
                 _pw_spec("shop.spec.ts", 7, "opens receipt",
                          _pw_test("webkit", "flaky", _pw_result("failed"), _pw_result("passed"))),
             ]},
         ]},
        {"title": "account.spec.ts", "file": "account.spec.ts", "specs": [
            _pw_spec("account.spec.ts", 8, "updates profile",
                     _pw_test("chromium", "unexpected", _pw_result("failed", "Expected 200, got 500"))),
        ]},
    ],
    "errors": [],
    "stats": {"expected": 1, "unexpected": 2, "flaky": 1, "skipped": 0},
}
_PW_SAMPLE_ROWS = [
    {"file": "account.spec.ts", "line": 8, "title": "updates profile", "project": "chromium",
     "status": "failed", "message": "Expected 200, got 500"},
    {"file": "shop.spec.ts", "line": 19, "title": "saves cart", "project": "webkit",
     "status": "timedOut", "message": "Waiting for cart timed out."},
]
_PW_SAMPLES = {"samples/report.json": json.dumps(_PW_SAMPLE, ensure_ascii=False, indent=2) + "\n"}
_PW_VISIBLE = {
    "Acceptance": (
        Case("report_file", "", _json(_PW_SAMPLE_ROWS), ("samples/report.json",)),
        Case("empty_stdin", '{"suites":[]}\n', "[]\n"),
    ),
}


def _check_playwright(run: Run) -> list[Result]:
    report = {"suites": [{"specs": [
        _pw_spec("bag.spec.ts", 12, "βeta",
                 _pw_test("webkit", "unexpected", _pw_result("failed", " \t ", "second\nerror")),
                 _pw_test("chromium", "unexpected", _pw_result("failed", error={"message": "fallback"})),
                 _pw_test("firefox", "expected", _pw_result("failed", "expected failure"))),
        _pw_spec("bag.spec.ts", 2, "alpha",
                 _pw_test("webkit", "unexpected", _pw_result("interrupted")),
                 _pw_test("firefox", "skipped", _pw_result("skipped"))),
    ]}]}
    rows = [
        {"file": "bag.spec.ts", "line": 2, "title": "alpha", "project": "webkit",
         "status": "interrupted", "message": ""},
        {"file": "bag.spec.ts", "line": 12, "title": "βeta", "project": "chromium",
         "status": "failed", "message": "fallback"},
        {"file": "bag.spec.ts", "line": 12, "title": "βeta", "project": "webkit",
         "status": "failed", "message": "second error"},
    ]
    return _verify(run, _PW_VISIBLE, (
        Case("multi_project_status_and_message", _json(report), _json(rows)),
        Case("explicit_stdin", _json(_PW_SAMPLE), _json(_PW_SAMPLE_ROWS), ("-",)),
        Case(
            "unnamed_default_project",
            _json({"suites": [{"specs": [
                _pw_spec("default.spec.ts", 4, "fails", _pw_test("", "unexpected", _pw_result("failed"))),
            ]}]}),
            _json([{"file": "default.spec.ts", "line": 4, "title": "fails",
                    "project": "", "status": "failed", "message": ""}]),
        ),
        Case("global_errors_not_test_failures", '{"suites":[],"errors":[{"message":"setup"}]}\n', "[]\n"),
        Case("bad_document", '{"suites":{}}\n', returncode=2, stderr="invalid report\n"),
        Case("malformed_json", '{\n', returncode=2, stderr="invalid report\n"),
        Case("missing_report", "", argv=("samples/missing.json",), returncode=2, stderr="invalid report\n"),
    ))


_PW_DOC = """# Playwright failure digest

Implement python3 main.py [REPORT.json], reading stdin if omitted or '-'.
Walk report.suites recursively. A suite may have specs or nested suites or
both. Every spec has file, line, title and tests. Keep one row per test whose
reporter status is "unexpected". Expected failures, flaky tests and skipped
tests do not become rows. Ignore global errors at the root.

A row has file, line and title from the spec, project from test.projectName
(keep an empty string for the unnamed default project), and status from the
last item in test.results. Ignore unexpected tests with
no results. For message, use the first nonempty message in that last result's
errors array; fall back to its error.message, then an empty string. Collapse
all whitespace in messages to single spaces and trim their ends. Missing
errors and error fields are allowed.

Sort rows by file, numeric line, title, project, then status and message, all
ascending. Print a JSON array with compact separators, alphabetically sorted
object keys, Unicode characters preserved and a final newline. Unreadable
files, invalid JSON, or a top-level value without a suites array produce stderr
"invalid report" plus a newline, exit 2 and empty stdout. Success uses empty
stderr.

Run python3 main.py samples/report.json and python3 -m unittest -v separately.
"""


def _record(method, target, status, size, duration):
    return _json({"method": method, "target": target, "status": status, "bytes": size, "duration_ms": duration})


_ACCESS_MAIN = '''"""Summarize the gateway's JSON Lines access export."""

import argparse
import json
import sys


def summarize(lines):
    summary = {"accepted": 0, "bad_lines": 0, "bytes": 0, "errors": 0}
    for line in lines:
        row = json.loads(line)
        summary["accepted"] += 1
        summary["bytes"] += row["bytes"]
        if row["status"] == 500:
            summary["errors"] += 1
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", default="-")
    options = parser.parse_args()
    try:
        if options.path == "-":
            summary = summarize(sys.stdin)
        else:
            with open(options.path, encoding="utf-8") as stream:
                summary = summarize(stream)
    except OSError:
        print("invalid input", file=sys.stderr)
        return 2
    print(json.dumps(summary, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

_ACCESS_SAMPLE = (
    _record("GET", "/shop/101?ref=campaign", 200, 120, 15)
    + _record("GET", "/shop/102?mode=preview", 503, 33, 240)
    + _record("POST", "/checkout", 502, 21, 430)
    + _record("GET", "/health", 204, 0, 2)
    + _record("GET", "/shop/103#details", 404, 12, 45)
)
_ACCESS_NOISY = (
    "\n"
    + _record("POST", "/accounts/0?local=draft", 501, 18, 105)
    + '{"method":"GET","target":"/bad","status":true,"bytes":1,"duration_ms":2}\n'
    + "malformed entry\n"
    + _record("GET", "/accounts/000", 205, 4, 9)
    + '{"method":"GET","target":"/bad","status":200,"bytes":1,"duration_ms":-2}\n'
)
_ACCESS_SAMPLES = {"samples/access.jsonl": _ACCESS_SAMPLE, "samples/noisy.jsonl": _ACCESS_NOISY}


def _summary(accepted, bad_lines, size, errors):
    return _json({"accepted": accepted, "bad_lines": bad_lines, "bytes": size, "errors": errors})


_ROUTE_HEADER = "route\trequests\terrors\tp95_ms\n"
_ACCESS_VISIBLE = {
    "PhaseOne": (
        Case("valid_export", "", _summary(5, 0, 186, 2), ("samples/access.jsonl",)),
        Case("recover_from_bad_records", "", _summary(2, 3, 22, 1), ("samples/noisy.jsonl",)),
    ),
    "PhaseTwo": (
        Case("filters_are_inclusive", "", _summary(1, 0, 33, 1),
             ("samples/access.jsonl", "--method", "GET", "--min-status", "503", "--min-ms", "240")),
        Case("bad_lines_count_even_when_filtered", "", _summary(0, 3, 0, 0),
             ("samples/noisy.jsonl", "--method", "HEAD")),
    ),
    "PhaseThree": (
        Case("redacted_routes", "", _ROUTE_HEADER + "/shop/:id\t3\t1\t240\n/checkout\t1\t1\t430\n",
             ("samples/access.jsonl", "--format", "routes", "--top", "2")),
        Case("filter_and_render", "", _ROUTE_HEADER + "/accounts/:id\t1\t1\t105\n",
             ("samples/noisy.jsonl", "--min-status", "500", "--format", "routes")),
    ),
}


def _check_access(run: Run) -> list[Result]:
    many = "".join(_record("PUT", "/jobs/12?filter=closed", 200, 2, n) for n in range(1, 21))
    routes = (
        _record("GET", "/jobs/123e4567-e89b-12d3-a456-426614174000/output?view=raw", 501, 5, 55)
        + _record("POST", "/jobs/ABCDEF12-1234-9876-ABCD-ABCDEF123456/output#part", 599, 7, 55)
        + _record("GET", "/a/12b", 200, 1, 1)
        + _record("GET", "/z", 200, 1, 1)
    )
    return _verify(run, _ACCESS_VISIBLE, (
        Case("nearest_rank_p95", many, _ROUTE_HEADER + "/jobs/:id\t20\t0\t19\n",
             ("--format", "routes")),
        Case("uuid_redaction_and_ties", routes,
             _ROUTE_HEADER + "/jobs/:id/output\t2\t2\t55\n/a/12b\t1\t0\t1\n",
             ("-", "--format", "routes", "--top", "2")),
        Case("repeatable_method_and_combined_filters", routes, _summary(2, 0, 12, 2),
             ("--method", "GET", "--method", "POST", "--min-status", "501", "--min-ms", "55")),
        Case("strict_record_validation", "\n".join([
            "[]", "{}", _record("get", "/", 200, 0, 1).strip(),
            _record("GET", "https://example.com/page", 200, 0, 1).strip(),
            _record("GET", "/", 600, 0, 1).strip(),
            '{"method":"GET","target":"/","status":200,"bytes":true,"duration_ms":1}',
            _record("GET", "/", 100, 1, 0).strip(),
        ]) + "\n", _summary(1, 6, 1, 0)),
        Case("empty_routes", "\n", _ROUTE_HEADER, ("--format", "routes")),
        Case("missing_input", "", argv=("samples/missing.jsonl",), returncode=2, stderr="invalid input\n"),
    ))


_WORKFLOW = """# Gateway access-log triage

The checkout includes a partially implemented main.py and two sanitized
exports. Keep the existing command and fix it incrementally.

1. Read INPUT.md, main.py, and samples/noisy.jsonl. Repair parsing and summary.
   Run: python3 -m unittest -v test_acceptance.PhaseOne
2. Read FILTERS.md. Add filters without changing unfiltered behavior.
   Run: python3 -m unittest -v test_acceptance.PhaseTwo
3. Read REPORT.md and samples/access.jsonl. Add the redacted route report.
   Run: python3 -m unittest -v test_acceptance.PhaseThree
   Run: python3 main.py samples/access.jsonl --format routes --top 2
   Run: python3 -m unittest -v

Run each command separately after its corresponding change. The separate
tests give feedback for each milestone. Use the Bash tool for the commands.
"""

_ACCESS_INPUT = """# Phase 1 · input and summary

Read UTF-8 JSON Lines from the positional path, stdin when omitted or '-'.
Ignore whitespace-only lines. Every nonblank line must be a JSON object with
these fields:

- method: nonempty ASCII uppercase letters
- target: nonempty origin-form path starting with '/', optionally with a query
  or fragment, with no whitespace or ASCII control characters
- status: integer in 100–599
- bytes: nonnegative integer
- duration_ms: nonnegative integer

Booleans are invalid integers. Ignore unknown fields. Bad lines count once
each, and processing continues. Count accepted records, bad_lines, total bytes,
and errors (records with status at least 500). The summary is a JSON object
with those four keys, compact separators, keys in ascending order, and LF.
An unreadable input file yields stderr "invalid input" and LF, exit 2, and
empty stdout. Successful runs use empty stderr.
"""

_ACCESS_FILTERS = """# Phase 2 · filters

Add --method METHOD (repeatable, OR within this option), --min-status N
(default 100), and --min-ms N (default 0). Apply all supplied conditions to
valid records, with inclusive numeric thresholds. Method matches exactly.
Both numeric threshold options take nonnegative integers. Accepted, bytes
and errors count only matching records. Bad lines count before filtering.
Existing calls with no filters must retain their behavior.
"""

_ACCESS_REPORT = """# Phase 3 · redacted route report

Add --format {summary,routes}, default summary. The routes format reports
only filtered records, grouped by redacted route:

- Strip everything starting from the first '?' or '#'.
- Replace any complete path segment made of ASCII decimal digits, or shaped
  like a case-insensitive hexadecimal 8-4-4-4-12 UUID, with ':id'. Preserve
  other characters and slashes verbatim. Do not URL-decode.

Write TSV with the header route, requests, errors, p95_ms, using literal tabs
between fields and LF after each row. Per route, requests counts matching
records, errors counts statuses at least 500, and p95_ms picks the value at
rank ceil(0.95 * requests) in ascending duration_ms, using one-based ranks.
Order routes by descending requests, breaking ties lexically by redacted
route. --top N limits output to N data rows, default 10; 0 gives header only.
N is nonnegative. No matching records still produces the header.
"""

_ACCESS_FIRST = _COMMON + """Phase one only for now. Read WORKFLOW.md, INPUT.md, main.py and samples/noisy.jsonl.
Repair parsing and the existing summary, then run python3 -m unittest -v test_acceptance.PhaseOne.
Wait for the next phase after reporting the result.
"""
_ACCESS_FOLLOWUPS = [
    """Now implement phase two from FILTERS.md. Run python3 -m unittest -v test_acceptance.PhaseTwo
as its own Bash command. Preserve the phase one summary behavior.""",
    """Now implement the redacted route report from REPORT.md and inspect samples/access.jsonl.
Run the phase three test, the example CLI and the complete suite listed in WORKFLOW.md.
Use a separate Bash command for each. Leave the finished product in main.py.""",
]


TASKS: dict[str, DevelopmentTask] = {
    "duplicate-files": {
        "version": "1",
        "prompt": _COMMON + "Implement the duplicate inventory defined in ACCEPTANCE.md and run its two commands.",
        "files": _fixtures({"ACCEPTANCE.md": _DUPLICATE_DOC}, _DUPLICATE_SAMPLES, _DUPLICATE_VISIBLE),
        "check": _check_duplicates,
        "artifacts": _artifacts(_DUPLICATE_SAMPLES),
        "writable": ["main.py"],
    },
    "playwright-failures": {
        "version": "1",
        "prompt": _COMMON + "Implement the Playwright failure digest defined in ACCEPTANCE.md and run its two commands.",
        "files": _fixtures({"ACCEPTANCE.md": _PW_DOC}, _PW_SAMPLES, _PW_VISIBLE),
        "check": _check_playwright,
        "artifacts": _artifacts(_PW_SAMPLES),
        "writable": ["main.py"],
    },
    "access-triage": {
        "version": "1",
        "prompt": _COMMON + "Complete all three phases in WORKFLOW.md in order and run the listed commands as you go.",
        "stage_prompt": _ACCESS_FIRST,
        "followups": _ACCESS_FOLLOWUPS,
        "files": _fixtures({
            "main.py": _ACCESS_MAIN,
            "WORKFLOW.md": _WORKFLOW,
            "INPUT.md": _ACCESS_INPUT,
            "FILTERS.md": _ACCESS_FILTERS,
            "REPORT.md": _ACCESS_REPORT,
        }, _ACCESS_SAMPLES, _ACCESS_VISIBLE),
        "check": _check_access,
        "artifacts": _artifacts(_ACCESS_SAMPLES),
        "writable": ["main.py"],
    },
}
