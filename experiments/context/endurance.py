"""Staged, offline development workload for a benchmark history CLI."""

import csv
import io
import json
import math
from typing import TypedDict

from tasks import Case, RequiredTask, Result, Run


class EnduranceTask(RequiredTask, total=False):
    files: dict[str, str]
    artifacts: list[str]
    writable: list[str]
    stage_prompt: str
    followups: list[str]


CSV_FIELDS = (
    "suite", "effort", "harness", "runs", "tasks_total", "tasks_passed",
    "checks_total", "checks_passed", "seconds", "tokens",
)


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _equivalent(actual, expected):
    if type(expected) in (int, float):
        return type(actual) in (int, float) and (
            actual == expected if type(expected) is int else math.isclose(actual, expected, rel_tol=1e-5, abs_tol=1e-6)
        )
    if isinstance(expected, dict):
        return isinstance(actual, dict) and actual.keys() == expected.keys() and all(
            _equivalent(actual[key], value) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            _equivalent(left, right) for left, right in zip(actual, expected)
        )
    return type(actual) is type(expected) and actual == expected


def _csv_rows(output):
    reader = csv.DictReader(io.StringIO(output, newline=""))
    if tuple(reader.fieldnames or ()) != CSV_FIELDS:
        raise ValueError("wrong CSV header")
    rows = []
    for row in reader:
        if set(row) != set(CSV_FIELDS) or None in row.values():
            raise ValueError("wrong CSV row width")
        rows.append({
            **{key: row[key] for key in CSV_FIELDS[:3]},
            **{key: int(row[key]) for key in CSV_FIELDS[3:] if key != "seconds"},
            "seconds": float(row["seconds"]),
        })
    return rows


def _requests_csv(case):
    return case.argv[-2:] == ("--format", "csv")


def _compare_case(run, case):
    try:
        actual = run(list(case.argv), case.stdin)
        if actual.returncode != case.returncode:
            return "unexpected exit status"
        if actual.stderr != case.stderr:
            return "unexpected stderr"
        if case.returncode:
            return "" if actual.stdout == case.stdout else "unexpected stdout"
        expected = json.loads(case.stdout)
        value = _csv_rows(actual.stdout) if _requests_csv(case) else json.loads(actual.stdout)
        return "" if _equivalent(value, expected) else "unexpected report data"
    except (ValueError, TypeError, csv.Error):
        return "invalid report format"
    except Exception:
        return "runner error"


def _acceptance_file(classes):
    # The visible tests assert semantic reports and use only the offline CLI.
    lines = [
        '"""Run with python3 -m unittest -v."""',
        "import csv",
        "import io",
        "import json",
        "import math",
        "import subprocess",
        "import sys",
        "import unittest",
        "",
        "",
        "def equivalent(actual, expected):",
        "    if type(expected) is float:",
        "        return type(actual) in (int, float) and math.isclose(actual, expected, rel_tol=1e-5, abs_tol=1e-6)",
        "    if isinstance(expected, dict):",
        "        return isinstance(actual, dict) and actual.keys() == expected.keys() and all(",
        "            equivalent(actual[key], value) for key, value in expected.items()",
        "        )",
        "    if isinstance(expected, list):",
        "        return isinstance(actual, list) and len(actual) == len(expected) and all(",
        "            equivalent(value, target) for value, target in zip(actual, expected)",
        "        )",
        "    return actual == expected and (type(actual) is bool) == (type(expected) is bool)",
        "",
    ]
    for phase, cases in classes.items():
        lines.append(f"class {phase}(unittest.TestCase):")
        for case in cases:
            lines.extend((
                f"    def test_{case.name}(self):",
                f"        result = subprocess.run([sys.executable, 'main.py', *{list(case.argv)!r}],",
                "                                capture_output=True, text=True, timeout=6)",
                f"        self.assertEqual(result.returncode, {case.returncode!r}, result.stderr)",
                f"        self.assertEqual(result.stderr, {case.stderr!r})",
            ))
            if _requests_csv(case):
                lines.extend((
                    "        reader = csv.DictReader(io.StringIO(result.stdout))",
                    f"        self.assertEqual(reader.fieldnames, {list(CSV_FIELDS)!r})",
                    "        rows = list(reader)",
                    f"        expected = {json.loads(case.stdout)!r}",
                    "        self.assertEqual(len(rows), len(expected))",
                    "        for row, target in zip(rows, expected):",
                    "            self.assertEqual(set(row), set(target))",
                    "            for key, value in target.items():",
                    "                if key == 'seconds':",
                    "                    self.assertAlmostEqual(float(row[key]), value, places=5)",
                    "                elif type(value) is int:",
                    "                    self.assertEqual(int(row[key]), value)",
                    "                else:",
                    "                    self.assertEqual(row[key], value)",
                ))
            else:
                lines.extend((
                    "        actual = json.loads(result.stdout)",
                    f"        self.assertTrue(equivalent(actual, {json.loads(case.stdout)!r}), actual)",
                ))
            lines.append("")
    return "\n".join(lines) + "\n"


def _task(task_id, seconds, tokens, *, version="1", passed=True, turns=2, **metrics):
    return {
        "id": task_id, "version": version, "passed": passed,
        "checks": [{"name": "startup", "passed": True}, {"name": "output", "passed": passed}],
        "metrics": {"seconds": seconds, "total_tokens": tokens, "turns": turns, **metrics},
    }


def _run(run_id, suite, effort, *tasks, round_id=None, pair_id=None, preflight="ready", **others):
    result = {
        "id": run_id, "suite": suite, "harness": "classic", "model": "qwen4:35b-a3b-nvfp4",
        "fork": "local/qwen4", "context": 1048576, "timestamp": "2026-12-16T09:00:00Z",
        "settings": {"effort": effort, "memory": "26G", "pi_version": "0.84.2"},
        "tasks": list(tasks),
    }
    if round_id is not None:
        result["round_id"] = round_id
    if pair_id is not None:
        result["pair_id"] = pair_id
    if preflight is not None:
        result["host_preflight"] = {"status": preflight}
    result.update(others)
    return result


def _summary(suite, effort, runs, tasks, passed, checks, successful_checks, seconds, tokens, harness="classic"):
    return dict(zip(CSV_FIELDS, (suite, effort, harness, runs, tasks, passed, checks, successful_checks, seconds, tokens)))


def _round_row(round_id, effort, dev, smoke, seconds, tokens, tasks, passed):
    return {"round_id": round_id, "effort": effort, "harness": "classic", "dev_id": dev, "smoke_id": smoke,
            "seconds": seconds, "tokens": tokens, "tasks": tasks, "passed": passed}


def _pair_row(pair_id, suite, low, high, seconds_delta, seconds_pct, tokens_delta, tokens_pct):
    return {"pair_id": pair_id, "suite": suite, "harness": "classic", "low_id": low, "high_id": high,
            "seconds_delta": seconds_delta, "seconds_pct": seconds_pct,
            "tokens_delta": tokens_delta, "tokens_pct": tokens_pct}


_WORKFLOW = """# History reporting handoff

The customer uses the synthetic history directories to review runs from the
pi-qwen benchmark. Their little inventory script needs a staged replacement.
Keep all changes in main.py. Read each linked specification when requested.

1. Repair inventory and bad-file handling in INVENTORY.md.
2. Add grouped summaries from SUMMARY.md.
3. Add complete-round accounting from ROUNDS.md.
4. Add matched effort deltas from PAIRS.md.
5. Add eligibility and reasons from QUALITY.md.
6. Add old exports and CSV delivery from EXPORT.md.

Each phase has its own acceptance class in test_acceptance.py (PhaseOne through
PhaseSix). Run the named unittest command after each change. Do not edit the
fixtures or test file. Run each command as a separate Bash invocation.
"""

_INVENTORY = """# Phase 1 / load a benchmark history directory

The CLI is python3 main.py HISTORY inventory. Read immediate, regular *.json
files in the directory. Ignore subdirectories, non-JSON files and symbolic
links. An unreadable or missing HISTORY causes exit 2 and empty stdout.
Write "invalid history" followed by LF to stderr in that case.

Current exports are JSON objects. Require id (a nonempty ASCII identifier
using letters, digits, hyphen, dot or underscore, first character alphanumeric),
suite ("dev" or "smoke"), harness and model (nonempty strings), context
(positive integer), settings with effort ("low" or "high") and tasks (nonempty
array). fork may be missing and defaults to model. Optional IDs round_id and
pair_id are either missing or nonempty strings. Ignore fields outside this
contract. For comparison, optional settings.memory and settings.pi_version
are strings when present.

Every task requires unique nonempty string id, nonempty string version,
passed (Boolean), checks (an array, possibly empty, of objects with Boolean
passed), and metrics. Require finite nonnegative seconds (integer or float),
nonnegative integer total_tokens and turns. Boolean numbers are invalid.
Optional metrics.errors and metrics.timeouts are nonnegative integers with
default zero. Any malformed task invalidates the whole file.

Return a JSON object {"runs": [...], "rejected": [...]}. runs lists accepted
IDs sorted ascending. rejected lists {"file": BASENAME, "reason": REASON}
ordered by file name. Use invalid_json for undecodable or unreadable JSON,
invalid_run for schema failures, and duplicate_id for each structurally valid
file sharing an ID with any other structurally valid file. Keep none of the
duplicates. A rejected file does not make the command fail. Success exits 0
with empty stderr. Do not emit raw documents or absolute paths.
"""

_SUMMARY = """# Phase 2 / group comparable work

Add python3 main.py HISTORY summary. Optional --suite dev|smoke and --effort
low|high filter this summary, combined with AND. Group accepted runs by
(suite, effort, harness) and sort rows by that tuple.

Each row has suite, effort, harness, runs (number of runs), tasks_total,
tasks_passed, checks_total, checks_passed, seconds (sum of task durations)
and tokens (sum of total_tokens). Count passed tasks and checks independently.
Use a JSON array of row objects. An empty selection emits [].

Keep the inventory contract. The summary is descriptive. The next phases will
apply stricter compatibility rules to comparison groups.
"""

_ROUNDS = """# Phase 3 / record complete rounds

Add python3 main.py HISTORY rounds. For accepted runs with round_id, group by
(round_id, effort). A usable group has exactly two members, one dev and one
smoke, with equal harness, model, effective fork, context, settings.memory,
and settings.pi_version. Missing optional settings compare equal to missing.
Task versions are not compared across different suites.

Return {"rows":[...],"skipped":[...]}, both arrays sorted by (round_id, effort).
A row has round_id, effort, harness, dev_id, smoke_id, seconds, tokens, tasks
(total), passed (task passes). Sum task metrics across the two member runs.
Skipped rows have round_id, effort and reason. A repeated suite gives
duplicate_member. Otherwise one missing suite gives incomplete, then differing
metadata gives incompatible. Ignore records without round_id
entirely for this command. A row with failed task checks may still be usable.
"""

_PAIRS = """# Phase 4 / compare matched effort pairs

Add python3 main.py HISTORY compare. For accepted runs with pair_id, group
by (pair_id, suite). A usable group has one low and one high run, with the
same harness, model, effective fork, context, settings.memory, and
settings.pi_version. It also has the same set of task (id, version) pairs,
regardless of task order.

Return {"rows":[...],"skipped":[...]}, both arrays sorted by (pair_id, suite).
A row has pair_id, suite, harness, low_id, high_id, seconds_delta,
seconds_pct, tokens_delta, tokens_pct. Deltas are high minus low. Percent
changes are 100 times delta divided by the low value. A zero denominator
emits JSON null. Keep signed deltas. Do not round before calculating.
Skipped rows have pair_id, suite and reason. A repeated effort gives
duplicate_member. Otherwise one missing effort gives incomplete, then differing
metadata gives incompatible. Ignore runs without pair_id.
"""

_QUALITY = """# Phase 5 / exclude unusable measurements

After loading and ID deduplication, classify every run by the first reason
that applies.
- no_model_response: sum of task metrics.turns is zero.
- timeout: any task metrics.timeouts is positive.
- execution_error: any task metrics.errors is positive.
- contended: host_preflight.status is "busy", or any task has a valid
  nonnegative integer host.gateway_completions greater than its metrics.turns.

A valid run with none of these reasons remains eligible by default, even if
preflight is missing. A genuine failed task or failed check remains part of
the pass-rate denominator. Inventory still lists accepted IDs.

Add python3 main.py HISTORY exclusions, returning a JSON array of {"id":ID,
"reason":REASON} in ascending id order. Exclude these runs from summary.
For rounds and compare, evaluate duplicate_member and incomplete first, then
emit reason ineligible for any complete group containing an excluded run,
then evaluate incompatible. Do not remove an excluded group member before
grouping, because that would obscure why an apparently complete group is absent.
"""

_EXPORT = """# Phase 6 / deliver legacy and spreadsheet output

An export with missing suite means smoke; missing settings.effort means low.
An optional field with an explicit invalid value is still an invalid run.
Historical tasks may omit checks, which means no check observations. Keep the
existing effective fork fallback. Do not use inferred names or file metadata
to infer effort or suite.

Add --require-ready to summary, rounds, compare and exclusions. After the
phase 5 rules, a run with no host_preflight.status equal to "ready" is excluded
with reason preflight_unknown when this option is used. Without the option,
keep the default inclusion policy from phase 5.

Add --format csv to summary, retaining JSON as default. The header is
suite,effort,harness,runs,tasks_total,tasks_passed,checks_total,checks_passed,
seconds,tokens. Emit one row per summary group in the same
order. Empty selection still emits the header. CSV quoting, line endings,
and representations of real-valued numbers may vary without changing their
decoded values. Maintain exit and stderr behavior for successful reports.
"""

_STARTER = '''"""Prototype for listing benchmark runs."""

import json
from pathlib import Path
import sys


def main():
    history = Path(sys.argv[1])
    runs = []
    for path in history.glob("*.json"):
        with path.open(encoding="utf-8") as stream:
            runs.append(json.load(stream)["id"])
    print(json.dumps({"runs": runs, "rejected": []}))


if __name__ == "__main__":
    main()
'''

_DOCS = {
    "WORKFLOW.md": _WORKFLOW,
    "INVENTORY.md": _INVENTORY,
    "SUMMARY.md": _SUMMARY,
    "ROUNDS.md": _ROUNDS,
    "PAIRS.md": _PAIRS,
    "QUALITY.md": _QUALITY,
    "EXPORT.md": _EXPORT,
}
_COMMON = """Develop an offline Python 3 benchmark history CLI using the standard library and main.py only.
Use the read, edit or write tools as needed. Keep fixtures and tests intact.
Run each requested test in a separate Bash command without chaining or redirection.
"""
_PHASES = (
    ("PhaseOne", "INVENTORY.md", "Repair the existing inventory and its validation."),
    ("PhaseTwo", "SUMMARY.md", "Add grouped summary and filters while preserving inventory."),
    ("PhaseThree", "ROUNDS.md", "Join only complete compatible dev/smoke rounds."),
    ("PhaseFour", "PAIRS.md", "Add signed high-minus-low paired deltas."),
    ("PhaseFive", "QUALITY.md", "Show exclusions and carry eligibility into all aggregate views."),
    ("PhaseSix", "EXPORT.md", "Support legacy exports, strict readiness and CSV delivery."),
)


def _phase_prompt(phase, document, instruction):
    return f"Read {document}. {instruction}\nRun python3 -m unittest -v test_acceptance.{phase} by itself."


def tasks_for_seed(seed):
    """Return one comparable long task for an explicitly chosen fixture seed."""
    if type(seed) is not int or not 0 <= seed <= 99:
        raise ValueError("fixture seed must be an integer between 0 and 99")
    s = seed * 3
    seconds = 12 + s
    tokens = 1000 + 20 * s
    low_dev = _run("alpha-dev-low", "dev", "low", _task("scan", seconds, tokens),
                   _task("digest", 4, 200, passed=False), round_id="alpha", pair_id="dev-pair")
    high_dev = _run("alpha-dev-high", "dev", "high", _task("digest", 3, 150),
                    _task("scan", seconds + 4, tokens - 100), round_id="alpha", pair_id="dev-pair")
    low_smoke = _run("alpha-smoke-low", "smoke", "low", _task("csv", 5, 500),
                     round_id="alpha", pair_id="smoke-pair")
    high_smoke = _run("alpha-smoke-high", "smoke", "high", _task("csv", 8, 400),
                      round_id="alpha", pair_id="smoke-pair")
    solo = _run("beta-dev-low", "dev", "low", _task("scan", 6, 300), round_id="beta")
    basic = [low_dev, high_dev, low_smoke, high_smoke, solo]

    no_resp = _run("missing-model", "dev", "low", _task("scan", 2, 0, turns=0, errors=1))
    timeout = _run("deadline", "dev", "low", _task("scan", 600, 88, timeouts=1))
    aborted = _run("aborted", "dev", "low", _task("scan", 6, 40, errors=1))
    overlap = _run("overlap", "smoke", "high", _task("csv", 10, 80), round_id="busy-round")
    overlap["tasks"][0]["host"] = {"gateway_completions": 3}
    contended = _run("busy", "dev", "low", _task("scan", 22, 140), preflight="busy", pair_id="busy-pair")
    clean_partner = _run("ready-high", "dev", "high", _task("scan", 18 + s, 110), pair_id="busy-pair",
                         round_id="busy-round")
    unknown = _run("unknown", "smoke", "low", _task("csv", 3, 70), preflight=None)
    quality = [no_resp, timeout, aborted, overlap, contended, clean_partner, unknown]

    legacy = _run("old-local", "smoke", "low", _task("csv", 4 + s, 90), preflight=None)
    legacy.pop("suite")
    legacy.pop("fork")
    legacy["settings"].pop("effort")
    legacy["tasks"][0].pop("checks")

    mismatch_a = _run("drift-dev", "dev", "low", _task("scan", 2, 50),
                      round_id="drift", pair_id="versioned")
    mismatch_b = _run("drift-smoke", "smoke", "low", _task("csv", 2, 50),
                      round_id="drift", context=524288)
    mismatch_high = _run("drift-high", "dev", "high", _task("scan", 2, 50, version="2"),
                         pair_id="versioned")
    zero_low = _run("zero-dev-low", "dev", "low", _task("scan", 0, 0), pair_id="zero")
    zero_high = _run("zero-dev-high", "dev", "high", _task("scan", 6 + s, 90), pair_id="zero")
    duplicate_a = _run("duplicate-a", "dev", "high", _task("scan", 2, 34), round_id="dup")
    duplicate_b = _run("duplicate-b", "dev", "high", _task("scan", 3, 35), round_id="dup")
    duplicate_c = _run("duplicate-c", "smoke", "high", _task("csv", 3, 36), round_id="dup")
    regression = [mismatch_a, mismatch_b, mismatch_high, zero_low, zero_high,
                  duplicate_a, duplicate_b, duplicate_c]
    duplicate_doc = _run("same-id", "smoke", "low", _task("csv", 1, 10))

    fixtures = {
        f"fixtures/{group}/{entry['id']}.json": _json(entry)
        for group, records in (("base", basic), ("quality", quality), ("legacy", [legacy]), ("regression", regression))
        for entry in records
    }
    fixtures.update({
        "fixtures/base/invalid.json": "{invalid\n",
        "fixtures/base/shape.json": _json({"id": "shape", "tasks": True}),
        "fixtures/base/ignore.txt": "Archived display notes.\n",
        "fixtures/base/nested/not-collected.json": _json(duplicate_doc),
        "fixtures/regression/duplicate-id-1.json": _json(duplicate_doc),
        "fixtures/regression/duplicate-id-2.json": _json(duplicate_doc),
    })

    base_summary = [
        _summary("dev", "high", 1, 2, 2, 4, 4, seconds + 7, tokens + 50),
        _summary("dev", "low", 2, 3, 2, 6, 5, seconds + 10, tokens + 500),
        _summary("smoke", "high", 1, 1, 1, 2, 2, 8, 400),
        _summary("smoke", "low", 1, 1, 1, 2, 2, 5, 500),
    ]
    exclusions = [
        {"id": "aborted", "reason": "execution_error"},
        {"id": "busy", "reason": "contended"},
        {"id": "deadline", "reason": "timeout"},
        {"id": "missing-model", "reason": "no_model_response"},
        {"id": "overlap", "reason": "contended"},
    ]
    visible = {
        "PhaseOne": (Case("valid_and_broken_files", "", _json({
            "runs": sorted(run["id"] for run in basic),
            "rejected": [{"file": "invalid.json", "reason": "invalid_json"},
                         {"file": "shape.json", "reason": "invalid_run"}],
        }), ("fixtures/base", "inventory")),),
        "PhaseTwo": (Case("group_runs_tasks_and_checks", "", _json(base_summary), ("fixtures/base", "summary")),),
        "PhaseThree": (Case("complete_rounds_and_one_missing_suite", "", _json({
            "rows": [
                _round_row("alpha", "high", "alpha-dev-high", "alpha-smoke-high", seconds + 15, tokens + 450, 3, 3),
                _round_row("alpha", "low", "alpha-dev-low", "alpha-smoke-low", seconds + 9, tokens + 700, 3, 2),
            ],
            "skipped": [{"round_id": "beta", "effort": "low", "reason": "incomplete"}],
        }), ("fixtures/base", "rounds")),),
        "PhaseFour": (Case("matched_pair_deltas", "", _json({
            "rows": [
                _pair_row("dev-pair", "dev", "alpha-dev-low", "alpha-dev-high",
                          3, 100 * 3 / (seconds + 4), -150, -100 * 150 / (tokens + 200)),
                _pair_row("smoke-pair", "smoke", "alpha-smoke-low", "alpha-smoke-high", 3, 60, -100, -20),
            ],
            "skipped": [],
        }), ("fixtures/base", "compare")),),
        "PhaseFive": (Case("quality_reasons_in_priority_order", "", _json(exclusions), ("fixtures/quality", "exclusions")),),
        "PhaseSix": (Case("legacy_delivered_as_csv", "", _json([
            _summary("smoke", "low", 1, 1, 1, 0, 0, 4 + s, 90),
        ]), ("fixtures/legacy", "summary", "--format", "csv")),),
    }
    hidden = (
        Case("every_duplicate_id_is_rejected", "", _json({
            "runs": sorted(run["id"] for run in regression),
            "rejected": [{"file": f"duplicate-id-{index}.json", "reason": "duplicate_id"} for index in (1, 2)],
        }), ("fixtures/regression", "inventory")),
        Case("both_summary_filters_are_applied", "", _json([base_summary[0]]),
             ("fixtures/base", "summary", "--suite", "dev", "--effort", "high")),
        Case("empty_filter_still_returns_csv_header", "", "[]",
             ("fixtures/legacy", "summary", "--suite", "dev", "--format", "csv")),
        Case("disallow_duplicate_and_drifting_rounds", "", _json({"rows": [], "skipped": [
            {"round_id": "drift", "effort": "low", "reason": "incompatible"},
            {"round_id": "dup", "effort": "high", "reason": "duplicate_member"},
        ]}), ("fixtures/regression", "rounds")),
        Case("version_mismatch_and_zero_pair_baseline", "", _json({
            "rows": [_pair_row("zero", "dev", "zero-dev-low", "zero-dev-high", 6 + s, None, 90, None)],
            "skipped": [{"pair_id": "versioned", "suite": "dev", "reason": "incompatible"}],
        }), ("fixtures/regression", "compare")),
        Case("exclusions_keep_pair_membership", "", _json({"rows": [], "skipped": [
            {"pair_id": "busy-pair", "suite": "dev", "reason": "ineligible"},
        ]}), ("fixtures/quality", "compare")),
        Case("exclusions_keep_round_membership", "", _json({"rows": [], "skipped": [
            {"round_id": "busy-round", "effort": "high", "reason": "ineligible"},
        ]}), ("fixtures/quality", "rounds")),
        Case("excluded_runs_are_not_summarized_and_unknown_is_kept", "", _json([
            _summary("dev", "high", 1, 1, 1, 2, 2, 18 + s, 110),
            _summary("smoke", "low", 1, 1, 1, 2, 2, 3, 70),
        ]), ("fixtures/quality", "summary")),
        Case("strict_readiness_preserves_other_reasons", "", _json(exclusions + [
            {"id": "unknown", "reason": "preflight_unknown"},
        ]), ("fixtures/quality", "exclusions", "--require-ready")),
        Case("missing_history_fails_cleanly", "", argv=("fixtures/missing", "inventory"),
             returncode=2, stderr="invalid history\n"),
    )

    def check(run: Run) -> list[Result]:
        cases = [case for phase in visible.values() for case in phase] + list(hidden)
        results = []
        for case in cases:
            error = _compare_case(run, case)
            results.append({"name": case.name, "passed": not error, "error": error})
        return results

    phase_prompts = [_phase_prompt(*phase) for phase in _PHASES]
    task: EnduranceTask = {
        "version": f"1.seed{seed}",
        "prompt": _COMMON + "Read WORKFLOW.md. Complete all six phases in order and run their tests as you go.",
        "stage_prompt": _COMMON + "Read WORKFLOW.md and main.py first.\n" + phase_prompts[0]
                        + "\nComplete only this phase before responding; more requirements will follow.",
        "followups": [prompt + "\nComplete only this phase before responding." for prompt in phase_prompts[1:-1]]
                     + [phase_prompts[-1] + "\nRun python3 main.py fixtures/base rounds as its own Bash command."
                        "\nRun python3 -m unittest -v separately to check all phases."],
        "files": {"main.py": _STARTER, **_DOCS, **fixtures, "test_acceptance.py": _acceptance_file(visible)},
        "artifacts": ["main.py", "test_acceptance.py", *_DOCS, *[
            name for name in fixtures if not name.startswith("fixtures/regression/")
        ]],
        "writable": ["main.py"],
        "check": check,
    }
    return {"rounds-audit": task}


TASKS = tasks_for_seed(0)
