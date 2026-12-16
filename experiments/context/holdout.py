#!/usr/bin/env python3
"""Score explicitly selected dev bundles on fresh, offline regression fixtures."""

import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

from bench import inspect_program
from tasks import Case


SOURCE_LIMIT = 128 * 1024
ROUTE_HEADER = "route\trequests\terrors\tp95_ms\n"


def json_line(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"


def write_fixture(work, name, data):
    path = work / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


def duplicate_cases(work):
    payload = bytes(range(256)) * 32
    snapshot = payload + b"\x00"
    alternatives = payload + b"\x01"
    manifest = b"backup image\n" * 8192
    reports = (
        ("exports/day one/manifest.raw", manifest),
        ("exports/day two/manifest-copy.raw", manifest),
        ("exports/A/front.bin", snapshot),
        ("exports/Z/front copy.bin", snapshot),
        ("exports/B/back.bin", alternatives),
        ("exports/Y/back copy.bin", alternatives),
        ("exports/Z/false match.bin", payload + b"\x02"),
        ("links/raw/photo.bin", snapshot),
        ("links/retained.bin", snapshot),
        ("links/raw/other.bin", alternatives),
        ("empties/.empty", b""),
        ("empties/nested/.index", b""),
        ("empties/nested/readme", b"readme"),
    )
    for name, data in reports:
        write_fixture(work, name, data)
    (work / "links" / "alias-dir").symlink_to("raw", target_is_directory=True)
    (work / "links" / "alias-file.bin").symlink_to("retained.bin")
    (work / "links" / "broken.bin").symlink_to("absent.bin")
    groups = [
        {"bytes": len(manifest), "paths": ["day one/manifest.raw", "day two/manifest-copy.raw"]},
        {"bytes": len(snapshot), "paths": ["A/front.bin", "Z/front copy.bin"]},
        {"bytes": len(alternatives), "paths": ["B/back.bin", "Y/back copy.bin"]},
    ]
    return (
        Case("binary_prefix_collisions_and_size_ties", "", json_line(groups), ("exports",)),
        Case("skip_directory_file_and_broken_symlinks", "", json_line([
            {"bytes": len(snapshot), "paths": ["raw/photo.bin", "retained.bin"]},
        ]), ("links",)),
        Case("include_hidden_empty_files", "", json_line([
            {"bytes": 0, "paths": [".empty", "nested/.index"]},
        ]), ("empties",)),
    )


def playwright_spec(file, line, title, tests):
    return {"file": file, "line": line, "title": title, "tests": tests}


def playwright_test(project, outcome, *results):
    return {"projectName": project, "status": outcome, "results": list(results)}


def playwright_row(file, line, title, project, status, message):
    return {"file": file, "line": line, "title": title, "project": project, "status": status, "message": message}


def playwright_cases(work):
    retry = playwright_test(
        "webkit", "unexpected",
        {"status": "failed", "errors": [{"message": "stale failure"}]},
        {"status": "timedOut", "errors": [{"message": "  Waiting\u00a0for invoice\r\npreview.  "}]},
    )
    unexpected_pass = playwright_test("chromium", "unexpected", {"status": "passed", "errors": []})
    unexpected_pass["expectedStatus"] = "failed"
    absent_result = playwright_test("firefox", "unexpected")
    suite_file = "billing/checkout.spec.ts"
    mixed_report = {"suites": [{
        "specs": [playwright_spec(suite_file, 32, "Invoice preview", [retry, absent_result])],
        "suites": [{"suites": [{"specs": [
            playwright_spec(suite_file, 5, "Expected bug resolves", [unexpected_pass]),
        ]}]}],
    }]}
    write_fixture(work, "fixtures/billing.json", json_line(mixed_report))

    repeated_report = {"suites": [{"specs": [playwright_spec("sync.spec.ts", 6, "Send again", [
        playwright_test("desktop", "unexpected", {"status": "timedOut", "error": {"message": " timed out "}}),
        playwright_test("desktop", "unexpected", {"status": "failed", "error": {"message": "  Zebra\n   reply  "}}),
        playwright_test("desktop", "unexpected", {"status": "failed", "errors": [{"message": "Alpha reply"}]}),
    ])]}]}
    return (
        Case("nested_suite_and_latest_retry", "", json_line([
            playwright_row(suite_file, 5, "Expected bug resolves", "chromium", "passed", ""),
            playwright_row(suite_file, 32, "Invoice preview", "webkit", "timedOut", "Waiting for invoice preview."),
        ]), ("fixtures/billing.json",)),
        Case("same_project_repeat_status_and_message_sort", json_line(repeated_report), json_line([
            playwright_row("sync.spec.ts", 6, "Send again", "desktop", "failed", "Alpha reply"),
            playwright_row("sync.spec.ts", 6, "Send again", "desktop", "failed", "Zebra reply"),
            playwright_row("sync.spec.ts", 6, "Send again", "desktop", "timedOut", "timed out"),
        ])),
        Case("unexpected_test_without_execution", json_line({"suites": [{"specs": [
            playwright_spec("setup.spec.ts", 14, "Session unavailable", [absent_result]),
        ]}]}), "[]\n"),
    )


def access_record(method, target, status, size, duration):
    return json_line({"method": method, "target": target, "status": status, "bytes": size, "duration_ms": duration})


def access_cases(work):
    latency = [41, 7, 19, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 8, 20, 21, 22, 23, 200, 89, 24]
    traffic = "".join(
        access_record("GET", f"/feeds/{1000 + index}?view=draft", 503 if index % 7 == 0 else 200, 512, duration)
        for index, duration in enumerate(latency)
    )
    traffic += access_record("GET", "/health", 200, 64, 2)
    write_fixture(work, "fixtures/synthetic-access.jsonl", traffic)

    verbatim = (
        access_record("GET", "/asset//0004/%31#section?flag=synthetic", 599, 6, 80)
        + access_record("GET", "/asset//0006/%31?flag=synthetic#section", 200, 2, 8)
        + access_record("GET", "/asset//0004/1", 200, 1, 10)
    )
    noisy = (
        access_record("GET", "/accounts/\u0000", 503, 12, 30)
        + access_record("GET", "/accounts/\u007f", 503, 12, 30)
        + access_record("GET", "/accounts/14", 503, 12, True)
        + access_record("GET", "/accounts/15", 508, 22, 17)
        + access_record("POST", "/accounts/16", 503, 33, 601)
        + " \t \n"
    )
    return (
        Case("shuffled_latencies_and_sorting", "",
             ROUTE_HEADER + "/feeds/:id\t21\t3\t89\n/health\t1\t0\t2\n",
             ("fixtures/synthetic-access.jsonl", "--format", "routes")),
        Case("preserve_encoded_segment_and_repeated_slashes", verbatim,
             ROUTE_HEADER + "/asset//:id/%31\t2\t1\t80\n/asset//:id/:id\t1\t0\t10\n",
             ("--format", "routes")),
        Case("zero_top_keeps_header_with_matching_records", verbatim, ROUTE_HEADER,
             ("--format", "routes", "--top", "0")),
        Case("control_characters_and_boolean_duration_remain_bad_after_filter", noisy,
             json_line({"accepted": 1, "bad_lines": 3, "bytes": 22, "errors": 1}),
             ("--method", "GET", "--min-status", "508", "--min-ms", "17")),
    )


TASKS = {
    "duplicate-files": duplicate_cases,
    "playwright-failures": playwright_cases,
    "access-triage": access_cases,
}


def read_source(bundle, slug):
    # A directory descriptor and O_NOFOLLOW prevent a symlink from selecting another product.
    directory = os.open(bundle / slug, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        descriptor = os.open(
            "main.py", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory,
        )
        with os.fdopen(descriptor, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                return None
            content = stream.read(SOURCE_LIMIT + 1)
            return content if content.strip() and len(content) <= SOURCE_LIMIT else None
    finally:
        os.close(directory)


def evaluate_case(work, script, case, files):
    try:
        result = inspect_program(work, script, list(case.argv), case.stdin, files)
    except subprocess.TimeoutExpired:
        return "program timed out"
    except (OSError, ValueError, subprocess.SubprocessError):
        return "sandbox execution failed"
    if result.returncode != case.returncode:
        return "unexpected exit status"
    if result.stderr != case.stderr:
        return "unexpected stderr"
    if result.stdout != case.stdout:
        return "unexpected stdout"
    return ""


def score_bundle(bundle):
    """Return aggregate and per-task counts for one explicit dev bundle root."""
    bundle = Path(bundle)
    if bundle.is_symlink() or not bundle.is_dir():
        raise ValueError("expected a dev bundle directory")
    bundle = bundle.resolve()
    tasks = {}
    for slug, make_cases in TASKS.items():
        with tempfile.TemporaryDirectory(prefix="pi-qwen-holdout-") as directory:
            work = Path(directory).resolve()
            cases = make_cases(work)
            files = [path for path in work.rglob("*") if not path.is_symlink() and path.is_file()]
            try:
                source = read_source(bundle, slug)
            except OSError:
                source = None
            script = write_fixture(work, "main.py", source) if source is not None else None
            rows = []
            for case in cases:
                error = evaluate_case(work, script, case, files) if script is not None else "product unavailable"
                rows.append({"name": case.name, "passed": not error, "error": error})
            tasks[slug] = {"passed": sum(row["passed"] for row in rows), "total": len(rows), "checks": rows}
    return {
        "bundle": bundle.name,
        "passed": sum(task["passed"] for task in tasks.values()),
        "total": sum(task["total"] for task in tasks.values()),
        "tasks": tasks,
    }


def score_bundles(bundles):
    """Preserve the order of the supplied bundle paths."""
    return [score_bundle(bundle) for bundle in bundles]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundles", nargs="+", type=Path)
    options = parser.parse_args()
    try:
        results = score_bundles(options.bundles)
    except (OSError, ValueError):
        parser.exit(2, "Could not score the selected dev bundle directories.\n")
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
