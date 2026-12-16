"""Standalone programming tasks and deterministic CLI checks."""

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypedDict


Run = Callable[[list[str], str], subprocess.CompletedProcess[str]]


class Result(TypedDict):
    name: str
    passed: bool
    error: str


class RequiredTask(TypedDict):
    prompt: str
    check: Callable[[Run], list[Result]]
    version: str


class Task(RequiredTask, total=False):
    files: dict[str, str]


@dataclass(frozen=True)
class Case:
    name: str
    stdin: str
    stdout: str = ""
    argv: tuple[str, ...] = ()
    returncode: int = 0
    stderr: str = ""


def _preview(value: object) -> str:
    if isinstance(value, str) and len(value) > 160:
        return f"{value[:160]!r} ({len(value)} characters total)"
    return repr(value)


def _check(run: Run, cases: tuple[Case, ...]) -> list[Result]:
    results: list[Result] = []
    for case in cases:
        try:
            completed = run(list(case.argv), case.stdin)
            errors = [
                f"{attribute} expected {_preview(expected)}, got {_preview(actual)}"
                for attribute, expected, actual in (
                    ("returncode", case.returncode, completed.returncode),
                    ("stdout", case.stdout, completed.stdout),
                    ("stderr", case.stderr, completed.stderr),
                )
                if actual != expected
            ]
        except Exception as exc:
            errors = [f"{type(exc).__name__}: {_preview(str(exc))}"]
        results.append({"name": case.name, "passed": not errors, "error": "; ".join(errors)})
    return results


def _ledger_check(run: Run) -> list[Result]:
    return _check(run, (
        Case(
            "aggregate_and_order",
            "team,cents\nblue,100\nred,80\nblue,-20\namber,80\nzebra,150\n",
            "team,cents\nzebra,150\namber,80\nblue,80\nred,80\n",
        ),
        Case(
            "quoted_team_and_inclusive_minimum",
            'team,cents\r\n"east, ops",50\r\nwest,49\r\n"east, ops",-1\r\nwest,-1\r\n',
            'team,cents\n"east, ops",49\n',
            ("--min-cents", "49"),
        ),
        Case(
            "negative_and_zero_totals",
            "team,cents\ndebt,-3\nempty,9\nempty,-9\n",
            "team,cents\nempty,0\ndebt,-3\n",
        ),
        Case("header_only", "team,cents\n", "team,cents\n"),
        Case(
            "invalid_amount_after_valid_row",
            "team,cents\na,8\nb,2.5\n",
            returncode=2,
            stderr="invalid ledger\n",
        ),
        Case("invalid_header", "name,cents\na,8\n", returncode=2, stderr="invalid ledger\n"),
        Case(
            "invalid_extra_field",
            "team,cents\na,8,b\n",
            returncode=2,
            stderr="invalid ledger\n",
        ),
    ))


def _json_line(value: object) -> str:
    return json.dumps(value, separators=(",", ":")) + "\n"


def _windows_check(run: Run) -> list[Result]:
    return _check(run, (
        Case(
            "unsorted_nested_and_overlapping",
            _json_line([[10, 12], [2, 7], [3, 4], [6, 9], [-5, -2], [2, 7]]),
            _json_line([[-5, -2], [2, 9], [10, 12]]),
        ),
        Case(
            "touching_with_zero_gap",
            _json_line([[4, 8], [1, 4], [10, 11], [8, 10]]),
            _json_line([[1, 11]]),
        ),
        Case(
            "gap_threshold_and_transitive_merge",
            _json_line([[14, 16], [5, 6], [1, 3], [8, 11]]),
            _json_line([[1, 11], [14, 16]]),
            ("--gap", "2"),
        ),
        Case("empty", "[]\n", "[]\n", ("--gap", "3")),
        Case("zero_length", "[[4,4]]\n", returncode=2, stderr="invalid windows\n"),
        Case("reversed", "[[4,3]]\n", returncode=2, stderr="invalid windows\n"),
        Case("boolean_endpoint", "[[true,3]]\n", returncode=2, stderr="invalid windows\n"),
        Case("malformed_json", "[[1,3]\n", returncode=2, stderr="invalid windows\n"),
    ))


def _env_check(run: Run) -> list[Result]:
    return _check(run, (
        Case(
            "forward_and_transitive_references",
            "# project paths\nBIN=${ROOT}/bin\nROOT=/srv/${APP}\n\nAPP=build\n",
            "APP=build\nBIN=/srv/build/bin\nROOT=/srv/build\n",
        ),
        Case(
            "last_definition_and_filtered_output",
            "VALUE=${UNDEFINED}\nREPORT=${VALUE}=${VALUE}\nVALUE=new\n",
            "new=new\n",
            ("--get", "REPORT"),
        ),
        Case(
            "empty_value_and_literal_spacing",
            "X=  value $${EMPTY}  \nEMPTY=\n",
            "EMPTY=\nX=  value $  \n",
        ),
        Case(
            "substitution_is_not_rescanned",
            "A=resolved\nD=$\nX=${D}{A}\n",
            "${A}\n",
            ("--get", "X"),
        ),
        Case("empty", "# no settings\n\n", ""),
        Case(
            "missing_requested_name",
            "A=1\n",
            argv=("--get", "B"),
            returncode=2,
            stderr="invalid config\n",
        ),
        Case("unknown_reference", "A=${B}\n", returncode=2, stderr="invalid config\n"),
        Case(
            "cycle_even_with_get",
            "A=${B}\nB=${A}\nC=1\n",
            argv=("--get", "C"),
            returncode=2,
            stderr="invalid config\n",
        ),
        Case("invalid_name", "bad-key=1\n", returncode=2, stderr="invalid config\n"),
        Case("missing_equals", "A\n", returncode=2, stderr="invalid config\n"),
    ))


_ROUTING_SAMPLE = (
    '{"id":"a","team":"infra","status":"triggered","code":"disk","count":3}\n'
    '{"id":"b","team":"data","status":"cleared","code":"power","count":1}\n'
    '{"id":"c","team":"infra","status":"triggered","code":"queue","count":2}\n'
    '{"id":"d","team":"data","status":"triggered","code":"power","count":1}\n'
    '{"id":"e","team":"app","status":"triggered","code":"latency","count":7}\n'
)


def _routing_check(run: Run) -> list[Result]:
    sample_report = "page\tdata\t1\npage\tinfra\t3\nqueue\tapp\t7\nqueue\tinfra\t2\n"
    return _check(run, (
        Case("sample_export", _ROUTING_SAMPLE, sample_report),
        Case("file_input", "", sample_report, ("--file", "sample.jsonl")),
        Case(
            "cleared_duplicate_and_subthreshold_counts",
            '{"id":"x","team":"app","status":"triggered","code":"disk","count":2}\n'
            '{"id":"x","team":"app","status":"cleared","code":"disk","count":2}\n'
            '{"id":"y","team":"app","status":"triggered","code":"disk","count":2}\n'
            '{"id":"z","team":"app","status":"triggered","code":"disk","count":1}\n'
            '{"id":"w","team":"app","status":"triggered","code":"disk","count":2}\n',
            "queue\tapp\t5\n",
        ),
        Case(
            "last_state_replaces_team_and_counts",
            '{"id":"x","team":"old","status":"triggered","code":"power","count":5}\n'
            '{"id":"x","team":"new","status":"triggered","code":"timer","count":1}\n'
            '{"id":"y","team":"new","status":"triggered","code":"timer","count":2}\n',
            "queue\tnew\t3\n",
        ),
        Case("empty", "\n \n"),
        Case(
            "invalid_even_if_replaced",
            '{"id":"a","team":"infra","status":"triggered","code":"disk","count":true}\n'
            + _ROUTING_SAMPLE,
            returncode=2,
            stderr="invalid export\n",
        ),
        Case("malformed_json", "{\n", returncode=2, stderr="invalid export\n"),
        Case("missing_file", "", argv=("--file", "missing.jsonl"), returncode=2, stderr="invalid export\n"),
    ))


_ROUTING_FILES = {
    "main.py": '''"""Summarize a recorded alert export for the response team."""

import argparse
import sys


def summarize(lines):
    """Return the nonempty report rows in output order."""
    raise ValueError("routing not implemented")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", metavar="PATH", help="use a saved JSON Lines export")
    options = parser.parse_args()
    try:
        if options.file:
            with open(options.file, encoding="utf-8") as source:
                rows = summarize(source)
        else:
            rows = summarize(sys.stdin)
    except (OSError, ValueError):
        print("invalid export", file=sys.stderr)
        return 2
    for row in rows:
        print(row)
    return 0


if __name__ == "__main__":
    sys.exit(main())
''',
    "export-format.txt": """Alert state export, revision 2

Each nonblank line contains one JSON object. Ignore lines consisting only of
whitespace. The required object fields are:
  id      string identifying an event
  team    string identifying the owning team
  status  exactly "triggered" or "cleared"
  code    string identifying the reason
  count   positive JSON integer (booleans are invalid)
All string fields are nonempty and must contain no whitespace. Unknown object
fields are allowed. Validate all input records, even superseded ones.

Events can repeat. Only the last record for each id contributes to the report.
The final record can replace any field, including team and count. Never add
counts across revisions of the same event.

Read stdin by default. --file PATH reads a UTF-8 file instead. The sample
export can be used through either input path with identical results.
""",
    "routing-policy.txt": """Response team routing

After retaining the latest record per event, drop events whose latest status
is "cleared". For each retained event, route "power" events to page regardless
of count. Route "disk" to page if its own count is at least 3. Everything else
routes to queue. Choose the route before summing counts.

Add the counts grouped by route and team. Write one row per group sorted
first by route then by case-sensitive team name. Use three fields per row:
route, team, and decimal total, separated by literal tabs. End each row with
LF. There is no header. If the export yields no active groups, write nothing.

Unreadable files, malformed JSON and bad records produce exit status 2 with
"invalid export" and LF on stderr and empty stdout. Successful reports exit 0
with empty stderr. Use the sample export to verify your implementation.
""",
    "sample.jsonl": _ROUTING_SAMPLE,
}


_INTRO = "Write a standalone Python 3 standard-library CLI in main.py only. No bash is available.\n\n"

TASKS: dict[str, Task] = {
    "ledger-report": {
        "prompt": _INTRO + """Create a CSV ledger summary for an accounting export.

Read CSV from stdin with the exact header team,cents. Each subsequent CSV record
must contain a nonempty team name and a signed or unsigned base-10 ASCII integer
written without whitespace (optional + or - followed by digits). Support
standard CSV quoting and both LF and CRLF input.

Sum cents per exact team name. An optional --min-cents INTEGER drops totals
strictly below that amount. With no option, retain all totals. Write CSV to
stdout with the header team,cents, using minimal quoting and LF line endings.
Sort by descending total, breaking ties by ascending case-sensitive team name.
Include the header even when the output has no teams.

For a missing or incorrect header or an invalid record, write exactly
invalid ledger followed by a newline to stderr, exit 2, and keep stdout empty.
On success, exit 0 with empty stderr.
""",
        "check": _ledger_check,
        "version": "1",
    },
    "merge-windows": {
        "prompt": _INTRO + """Merge maintenance windows from a scheduling export.

Read a JSON array from stdin. Each entry must be a two-element JSON array
[start,end] with integer endpoints (no booleans or floats) and start < end.
Endpoints can be negative. Sort by start and combine overlapping or touching
windows. With optional --gap N (a nonnegative integer, default 0), also combine
windows if next.start - current.end <= N. A merged window ends at the maximum
end of its members. Apply this rule transitively.

Write the merged array in ascending start order as compact JSON with no
spaces, followed by a newline. An empty input array produces [] plus a newline.

For malformed JSON or invalid input structure or intervals, write exactly
invalid windows followed by a newline to stderr, exit 2, and keep stdout empty.
On success, exit 0 with empty stderr.
""",
        "check": _windows_check,
        "version": "1",
    },
    "resolve-env": {
        "prompt": _INTRO + """Resolve values in a small text configuration file.

Read LF-separated lines from stdin. Ignore empty lines and lines that start
with #. Every other line must be NAME=value, split at the first equals sign.
Names match [A-Z_][A-Z0-9_]*. Preserve value whitespace and allow empty values.
For repeated names use the last definition.

In values, replace each ${NAME} token (with NAME matching the same pattern)
with the referenced name's fully resolved value. Resolve forward and transitive
references, considering only the last definition of each name. Expand tokens
in each original value once, without rescanning the resulting substitutions.
All other text remains literal. Validate and resolve every final definition,
even with --get NAME.

By default write NAME=resolved-value lines sorted by ascending name. With
--get NAME, write only that name's resolved value followed by a newline.
With no definitions and no option, stdout is empty.

For an invalid definition, missing reference, reference cycle, or missing
--get name, write exactly invalid config followed by a newline to stderr,
exit 2, and keep stdout empty. On success, exit 0 with empty stderr.
""",
        "check": _env_check,
        "version": "1",
    },
    "route-events": {
        "prompt": """Finish the existing Python 3 standard-library CLI for an alert-state export.
Read main.py, export-format.txt, routing-policy.txt, and sample.jsonl before
editing. Patch main.py only, following the behavior in both text documents and
preserving the stdin and --file entry points. No bash is available.
""",
        "check": _routing_check,
        "files": _ROUTING_FILES,
        "version": "1",
    },
}
