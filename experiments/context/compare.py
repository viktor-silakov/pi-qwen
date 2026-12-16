#!/usr/bin/env python3
"""Compare explicit, complete context benchmark rounds and local held-out bundles."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import statistics
import sys
import tempfile

import holdout
import series


ROOT = Path(__file__).resolve().parent
SUITES = {"dev", "smoke"}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
SHA256 = re.compile(r"[0-9a-f]{64}")
MAX_RESULT_BYTES = 256 * 1024
ACCESS = "access-triage"
ACCESS_STAGES = ("phase_1", "phase_2", "phase_3")
TOKEN_METRICS = ("total_tokens", "input", "output", "cache_read", "cache_write", "max_input_tokens")
STRICT_DIAGNOSTICS = ("turns", "tool_calls", "tool_errors", "refusals", "errors", "timeouts",
                      "program_timeouts", "bash_test_runs", "bash_test_successes")


class ComparisonError(ValueError):
    """The selected measurements cannot support a comparison."""


def require(condition, reason):
    if not condition:
        raise ComparisonError(reason)


def identifier(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def read_result(path):
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError
        with path.open("rb") as file:
            content = file.read(MAX_RESULT_BYTES + 1)
        if len(content) > MAX_RESULT_BYTES:
            raise ValueError
        raw = json.loads(content)
        if not isinstance(raw, dict):
            raise ValueError
        return raw
    except (OSError, ValueError, RecursionError):
        raise ComparisonError(f"Unavailable or invalid run JSON: {path.name}.") from None


def requested_runs(references, history, effort):
    runs, wanted = [], set()
    for reference in references:
        path = Path(reference)
        if path.suffix == ".json":
            if path.name == reference:
                path = history / path
            runs.append(read_result(path))
        else:
            require(identifier(reference), "Round references must be local JSON paths or round identifiers.")
            require(reference not in wanted, f"Round {reference} was selected more than once.")
            wanted.add(reference)
    if wanted:
        require(history.is_dir(), "The selected history directory is unavailable.")
        found = set()
        for path in sorted(history.glob("*.json")):
            try:
                run = read_result(path)
            except ComparisonError:
                continue
            settings = run.get("settings")
            round_id = run.get("round_id")
            if (isinstance(round_id, str) and round_id in wanted and isinstance(settings, dict)
                    and settings.get("effort") == effort):
                runs.append(run)
                found.add(round_id)
        require(wanted == found, f"No matching {effort} runs for round(s): {', '.join(sorted(wanted - found))}.")
    return runs


def timestamp(run):
    raw = run.get("timestamp")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.utcoffset() is not None:
            return parsed
    except (AttributeError, ValueError):
        pass
    raise ComparisonError(f"Run {run['id']} has no usable timestamp.")


def count(row, name):
    value = row["metrics"].get(name)
    if name == "max_input_tokens" and value is None:
        context = row.get("context_metrics")
        if isinstance(context, dict):
            value = context.get("peak_input_tokens")
    require(type(value) is int and value >= 0, f"Task {row['id']} has no valid {name} measurement.")
    return value


def seconds(row):
    value = row["metrics"].get("seconds")
    try:
        valid = type(value) in (float, int) and 0 < value and math.isfinite(value)
    except OverflowError:
        valid = False
    require(valid, f"Task {row['id']} has no usable timing measurement.")
    return Decimal(str(value))


def outcomes(rows, field, task_id, allow_unknown=False):
    require(isinstance(rows, list), f"Task {task_id} has no valid {field} list.")
    result = {}
    for row in rows:
        require(isinstance(row, dict) and identifier(row.get("name")), f"Task {task_id} has an invalid {field} name.")
        name = row["name"]
        status = row.get("passed")
        require(name not in result and "passed" in row and (type(status) is bool or allow_unknown and status is None),
                f"Task {task_id} has invalid or duplicate {field} outcomes.")
        result[name] = status
    return result


def run_metadata(run, effort, gateway_only):
    require(identifier(run.get("id")) and identifier(run.get("round_id")), "Every selected run needs an id and round_id.")
    run_id = run["id"]
    suite, settings = run.get("suite"), run.get("settings")
    require(isinstance(suite, str) and suite in SUITES and identifier(run.get("harness")), f"Run {run_id} has no valid suite or harness.")
    require(type(run.get("context")) is int and run["context"] == 1_048_576, f"Run {run_id} has the wrong context limit.")
    require(all(isinstance(run.get(key), str) and run[key] for key in ("model", "fork")), f"Run {run_id} lacks model identity.")
    require(isinstance(settings, dict) and settings.get("effort") == effort, f"Run {run_id} does not use effort {effort}.")
    require(settings.get("initial_server_paused") is False, f"Run {run_id} has no evidence of a warm server.")
    require(all(isinstance(settings.get(key), str) and settings[key] for key in ("pi_version", "memory", "sampling"))
            and type(settings.get("max_tokens")) is int and settings["max_tokens"] > 0,
            f"Run {run_id} lacks comparable Pi settings.")
    try:
        settings_key = json.dumps(settings, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        raise ComparisonError(f"Run {run_id} has invalid settings.") from None
    tasks = run.get("tasks")
    require(isinstance(tasks, list) and len(tasks) == (3 if suite == "dev" else 4), f"Run {run_id} does not have a complete {suite} suite.")
    transfer = run.get("artifact_transfer")
    if "artifact_transfer" in run:
        require(transfer in ("complete", "unavailable"), f"Run {run_id} has an invalid artifact transfer status.")
    versions, rows = {}, []
    digests = {}
    for task in tasks:
        require(isinstance(task, dict) and identifier(task.get("id")) and identifier(task.get("version")),
                f"Run {run_id} has an invalid task id or version.")
        task_id = task["id"]
        require(task_id not in versions and type(task.get("passed")) is bool and isinstance(task.get("metrics"), dict),
                f"Task {task_id} has a duplicate id or missing result.")
        versions[task_id] = task["version"]
        if suite == "dev" and "main_py_sha256" in task:
            digest = task["main_py_sha256"]
            require(isinstance(digest, str) and SHA256.fullmatch(digest) is not None,
                    f"Run {run_id}/{task_id} has an invalid main.py SHA-256.")
            digests[task_id] = digest
        checks = outcomes(task.get("checks"), "checks", task_id)
        require(not task["passed"] or (checks and all(checks.values())), f"Task {task_id} has inconsistent check results.")
        stages = outcomes(task.get("stages", []), "stages", task_id, allow_unknown=True) if task_id == ACCESS else {}
        for key in ("turns", "errors", "timeouts"):
            count(task, key)
        host = task.get("host")
        require(isinstance(host, dict) and type(host.get("gateway_completions")) is int,
                f"Task {task_id} has no usable gateway count.")
        if not gateway_only:
            require(type(host.get("samples")) is int and host["samples"] > 0 and type(host.get("memory_pressure_peak")) is int
                    and host["memory_pressure_peak"] in (1, 2, 4), f"Task {task_id} has incomplete host telemetry.")
        rows.append((task, checks, stages))
    require(suite != "dev" or versions.keys() == holdout.TASKS.keys(), f"Run {run_id} does not cover the held-out dev tasks.")
    if gateway_only:
        require(series.gateway_isolated(run), f"Run {run_id} does not qualify for the token-only gateway comparison.")
    else:
        require(isinstance(run.get("host_preflight"), dict), f"Run {run_id} has no usable host preflight.")
        require(series.classify(run) == "clean", f"Run {run_id} is not a clean timing run.")
    return {"id": run_id, "round_id": run["round_id"], "suite": suite, "harness": run["harness"],
            "identity": (run["model"], run["fork"], settings_key), "versions": versions,
            "timestamp": timestamp(run), "rows": rows, "artifact_transfer": transfer, "main_py_digests": digests}


def select_rounds(references, history, effort, gateway_only):
    grouped, seen = defaultdict(dict), set()
    for raw in requested_runs(references, history, effort):
        run = run_metadata(raw, effort, gateway_only)
        round_id, suite = run["round_id"], run["suite"]
        require(run["id"] not in seen and suite not in grouped[round_id], f"Duplicate selected {suite} result for round {round_id}.")
        grouped[round_id][suite] = run
        seen.add(run["id"])
    for round_id, members in grouped.items():
        require(members.keys() == SUITES, f"Round {round_id} needs both a dev and a smoke result.")
    require(grouped, "No full rounds selected.")
    return [grouped[key] for key in sorted(grouped)]


def run_rows(rounds):
    return (run for round_runs in rounds for run in round_runs.values())


def validate_matching(selections):
    identity = selections[0][0]["dev"]["identity"]
    ids, rounds = set(), set()
    test_versions = {}
    for selection in selections:
        harnesses = set()
        for members in selection:
            round_id = members["dev"]["round_id"]
            require(round_id not in rounds, f"Round {round_id} may only appear in one comparison block.")
            rounds.add(round_id)
        for run in run_rows(selection):
            require(run["id"] not in ids, f"Run {run['id']} may only appear once.")
            ids.add(run["id"])
            harnesses.add(run["harness"])
            suite = run["suite"]
            test_versions.setdefault(suite, run["versions"])
            require(run["identity"] == identity, "Selected runs differ in model, fork or recorded settings.")
            require(test_versions[suite] == run["versions"], f"Selected {suite} runs differ in task ids or versions.")
        require(len(harnesses) == 1, "Each side of a comparison block must contain a single harness.")


def statistic(values):
    try:
        median = statistics.median(values)
        sd = statistics.stdev(values) if len(values) >= 2 else None
        mean = statistics.mean(values)
        summaries = {"median": median, "sd": sd, "cv_pct": sd / mean * 100 if sd is not None and mean else None}
        require(all(value is None or math.isfinite(value) for value in summaries.values()),
                "A round statistic exceeds the supported numeric range.")
        return {"n": len(values), **{key: float(value) if value is not None else None for key, value in summaries.items()}}
    except OverflowError:
        raise ComparisonError("A round statistic exceeds the supported numeric range.") from None


def performance(rounds, gateway_only):
    keys = TOKEN_METRICS if gateway_only else ("seconds", *TOKEN_METRICS, *STRICT_DIAGNOSTICS)
    values = {}
    for key in keys:
        observations = []
        for members in rounds:
            suites = ("dev",) if key in ("bash_test_runs", "bash_test_successes") else ("dev", "smoke")
            rows = [row for suite in suites for row, _, _ in members[suite]["rows"]]
            readings = [seconds(row) if key == "seconds" else count(row, key) for row in rows]
            observations.append(max(readings) if key == "max_input_tokens" else sum(readings))
        values[key] = observations
    return values


def acceptance_inventory(*sides):
    names = defaultdict(set)
    for side in sides:
        for run in run_rows(side):
            for task, checks, _ in run["rows"]:
                names[run["suite"], task["id"]].update(checks)
    require(all(names.values()), "Acceptance check evidence is unavailable for at least one task.")
    return names


def rate(passed, total):
    return {"passed": passed, "total": total, "rate": passed / total if total else None}


def at_least(candidate, control):
    return bool(candidate["total"] and control["total"] and
                candidate["passed"] * control["total"] >= control["passed"] * candidate["total"])


def quality(rounds, expected):
    tasks = checks = observed = access_passed = 0
    access_checks, access_observed, stages_passed, stages_tested = Counter(), Counter(), Counter(), Counter()
    for run in run_rows(rounds):
        for task, outcomes_by_check, stages in run["rows"]:
            tasks += task["passed"]
            observed += len(outcomes_by_check)
            checks += sum(outcomes_by_check.values())
            if run["suite"] == "dev" and task["id"] == ACCESS:
                access_passed += task["passed"]
                access_observed.update(outcomes_by_check.keys())
                access_checks.update(name for name, passed in outcomes_by_check.items() if passed)
                stages_tested.update(name for name, passed in stages.items() if passed is not None)
                stages_passed.update(name for name, passed in stages.items() if passed is True)
    n = len(rounds)
    expected_count = sum(map(len, expected.values())) * n
    return {"tasks": rate(tasks, len(expected) * n), "checks": rate(checks, expected_count),
            "check_coverage": rate(observed, expected_count), "access_triage": {
                "tasks": rate(access_passed, n),
                "checks": {name: {"passed": rate(access_checks[name], n), "observed": rate(access_observed[name], n)}
                           for name in sorted(expected["dev", ACCESS])},
                "stages": {name: {"passed": rate(stages_passed[name], n), "tested": rate(stages_tested[name], n)}
                           for name in ACCESS_STAGES},
            }}


def access_coverage(candidate, control):
    if not at_least(candidate["tasks"], control["tasks"]):
        return False
    for category in ("checks", "stages"):
        for name, outcomes_by_key in control[category].items():
            for key, score in outcomes_by_key.items():
                if not at_least(candidate[category][name][key], score):
                    return False
    return True


def bundle_paths(rounds, paths, artifacts):
    for members in rounds:
        dev = members["dev"]
        require(dev["artifact_transfer"] != "unavailable", f"Artifact transfer was unavailable for dev run {dev['id']}.")
    ids = [members["dev"]["id"] for members in rounds]
    if paths is None and artifacts is not None:
        require(artifacts.is_dir() and not artifacts.is_symlink(), "The selected artifact root is unavailable.")
        paths = [artifacts / run_id for run_id in ids]
    require(paths, "Supply the selected dev bundle directories or an explicit --artifacts directory.")
    by_id = {path.name: path for path in paths}
    require(set(by_id) == set(ids) and len(paths) == len(by_id), "Bundle directory names must match every selected dev run id exactly once.")
    for run_id, path in by_id.items():
        require(path.is_dir() and not path.is_symlink(), f"Dev bundle {run_id} is unavailable.")
    return [by_id[run_id] for run_id in ids]


def snapshot_bundles(rounds, paths, destination):
    """Seal the exact bytes that will be passed to held-out scoring."""
    snapshots, unverified = [], []
    verified = 0
    for members, path in zip(rounds, paths):
        dev = members["dev"]
        snapshot = destination / path.name
        for slug in holdout.TASKS:
            product = f"{dev['id']}/{slug}"
            expected = dev["main_py_digests"].get(slug)
            require(expected is not None or dev["artifact_transfer"] != "complete",
                    f"Generated main.py was unavailable for {product}.")
            try:
                source = holdout.read_source(path, slug)
            except OSError:
                source = None
            require(source is not None, f"Held-out product unavailable for {product}.")
            if expected is None:
                unverified.append({"bundle": dev["id"], "task": slug})
            else:
                require(sha256(source).hexdigest() == expected, f"SHA-256 mismatch for {product}/main.py.")
                verified += 1
            output = snapshot / slug / "main.py"
            try:
                output.parent.mkdir(parents=True)
                output.write_bytes(source)
            except OSError:
                raise ComparisonError("Could not prepare the local held-out snapshot.") from None
        snapshots.append(snapshot)
    return snapshots, {"status": "unverified" if unverified else "verified", "verified_products": verified,
                       "unverified_products": unverified}


def holdout_scores(snapshot):
    paths, provenance = snapshot
    try:
        scores = holdout.score_bundles(paths)
    except (OSError, ValueError):
        raise ComparisonError("Held-out scoring was unavailable for the selected dev bundles.") from None
    require(isinstance(scores, list) and len(scores) == len(paths), "Held-out scoring returned incomplete results.")
    total, passed, access_total, access_passed = 0, 0, 0, 0
    for score, path in zip(scores, paths):
        require(isinstance(score, dict) and score.get("bundle") == path.name and isinstance(score.get("tasks"), dict)
                and score["tasks"].keys() == holdout.TASKS.keys(), f"Held-out result is incomplete for {path.name}.")
        for task_id, task in score["tasks"].items():
            require(isinstance(task, dict), f"Held-out result is malformed for {path.name}/{task_id}.")
            rows = task.get("checks")
            measured = outcomes(rows, "held-out checks", task_id)
            require(measured and all(isinstance(row.get("error"), str) and
                                     row["error"] not in {"product unavailable", "sandbox execution failed"} for row in rows),
                    f"Held-out product or sandbox unavailable for {path.name}/{task_id}.")
            task_total, task_passed = len(measured), sum(measured.values())
            total += task_total
            passed += task_passed
            if task_id == ACCESS:
                access_total += task_total
                access_passed += task_passed
    return {"pooled": rate(passed, total), "access_triage": rate(access_passed, access_total),
            "provenance": provenance}


def summarize(rounds, measurements, acceptance, holdout_result):
    return {"n": len(rounds), "harness": rounds[0]["dev"]["harness"],
            "round_ids": [members["dev"]["round_id"] for members in rounds],
            "metrics": {key: statistic(values) for key, values in measurements.items()},
            "acceptance": acceptance, "held_out": holdout_result}


def evaluate(a, b, a_paths, b_paths, expected, *, gateway_only=False, confirmation=False, cached_a=None):
    minimum = 1 if confirmation else 2
    require(len(a) >= 2 and len(b) >= minimum, f"Need at least two A rounds and {minimum} B round(s) for this block.")
    a_metrics, b_metrics = performance(a, gateway_only), performance(b, gateway_only)
    for side in (a_metrics, b_metrics):
        require(statistics.median(side["total_tokens"]) > 0, "Median total token counts must be positive.")
    a_quality, b_quality = quality(a, expected), quality(b, expected)
    require(all(stage["tested"]["passed"] for stage in a_quality["access_triage"]["stages"].values()),
            "Access Triage stage test evidence is unavailable in A.")
    control = summarize(a, a_metrics, a_quality, cached_a if cached_a is not None else holdout_scores(a_paths))
    candidate = summarize(b, b_metrics, b_quality, holdout_scores(b_paths))
    a_tokens, b_tokens = (Fraction(statistics.median(side["total_tokens"])) for side in (a_metrics, b_metrics))
    token_win = b_tokens * 100 <= a_tokens * 95
    conditions = {
        "task_rate": at_least(b_quality["tasks"], a_quality["tasks"]),
        "check_rate": at_least(b_quality["checks"], a_quality["checks"]),
        "check_coverage": at_least(b_quality["check_coverage"], a_quality["check_coverage"]),
        "access_triage": access_coverage(b_quality["access_triage"], a_quality["access_triage"]),
        "held_out_rate": at_least(candidate["held_out"]["pooled"], control["held_out"]["pooled"]),
        "held_out_access_triage": at_least(candidate["held_out"]["access_triage"], control["held_out"]["access_triage"]),
    }
    deltas = {"total_tokens_pct": float((b_tokens / a_tokens - 1) * 100)}
    if gateway_only:
        conditions["efficiency"] = token_win
    else:
        a_time, b_time = (Fraction(statistics.median(side["seconds"])) for side in (a_metrics, b_metrics))
        conditions["efficiency"] = (token_win and b_time * 100 <= a_time * 110) or (
            b_time * 100 <= a_time * 90 and b_tokens <= a_tokens)
        deltas["seconds_pct"] = float((b_time / a_time - 1) * 100)
    return {"a": control, "b": candidate, "criteria": conditions, "deltas": deltas,
            "reasons": [key for key, met in conditions.items() if not met]}


def analyse(options):
    gateway_only = options.gateway_only
    a = select_rounds(options.a, options.history, options.effort, gateway_only)
    b = select_rounds(options.b, options.history, options.effort, gateway_only)
    require(len(a) >= 2 and len(b) >= 2, f"Search requires at least two rounds per side; selected A={len(a)}, B={len(b)}.")
    wants_repeat = options.repeat_b is not None
    require(wants_repeat or options.repeat_a is None, "Fresh A requires a fresh B selection.")
    require(not gateway_only or not wants_repeat, "Final confirmation requires strict timing rounds.")
    require(wants_repeat or (options.repeat_a_bundles is None and options.repeat_b_bundles is None),
            "Repeat bundles require a fresh B selection.")
    repeated_a = select_rounds(options.repeat_a, options.history, options.effort, False) if options.repeat_a else None
    repeated_b = select_rounds(options.repeat_b, options.history, options.effort, False) if wants_repeat else None
    selections = [side for side in (a, b, repeated_a, repeated_b) if side is not None]
    validate_matching(selections)
    expected = acceptance_inventory(*selections)
    if wants_repeat:
        require(repeated_a is not None or len(a) >= 5,
                "Reusing A in final confirmation requires five frozen control rounds or a fresh A selection.")
        require(repeated_a is None or len(repeated_a) >= 2, "Fresh A requires at least two clean rounds.")
        require(repeated_a is not None or options.repeat_a_bundles is None, "Fresh A bundles require a fresh A selection.")
        latest = max(run["timestamp"] for side in (a, b) for run in run_rows(side))
        for initial, fresh in ((a, repeated_a), (b, repeated_b)):
            if fresh is not None:
                require(initial[0]["dev"]["harness"] == fresh[0]["dev"]["harness"], "Fresh blocks must use the original harnesses.")
                require(all(run["timestamp"] > latest for run in run_rows(fresh)), "Fresh blocks must start after the search runs.")
    paths = [bundle_paths(side, bundles, options.artifacts) if side is not None else None
             for side, bundles in zip((a, b, repeated_a, repeated_b),
                                      (options.a_bundles, options.b_bundles, options.repeat_a_bundles, options.repeat_b_bundles))]
    with tempfile.TemporaryDirectory(prefix="pi-qwen-holdout-products-") as directory:
        snapshots = [snapshot_bundles(side, selected_paths, Path(directory)) if side is not None else None
                     for side, selected_paths in zip((a, b, repeated_a, repeated_b), paths)]
        search = evaluate(a, b, snapshots[0], snapshots[1], expected, gateway_only=gateway_only)
        result = {"mode": "gateway_token_only" if gateway_only else "strict", "effort": options.effort,
                  "decision": "rejected", "keep": False, "search": search, "reasons": search["reasons"],
                  "stage_evidence": "Stage outcomes record model-run test activity. Acceptance and held-out outcomes score the product independently."}
        if any(snapshot and snapshot[1]["status"] == "unverified" for snapshot in snapshots):
            result["warnings"] = ["Selected legacy products lack a recorded SHA-256. Their provenance is unverified."]
        if gateway_only:
            result["reasons"] = [*search["reasons"], "Token-only evidence cannot establish timing or a final keep."]
        if search["reasons"]:
            return result
        result["decision"] = "exploratory_win"
        if not gateway_only and not wants_repeat:
            result["reasons"] = ["Fresh candidate confirmation on clean timing rounds is required for keep."]
        if wants_repeat:
            cache = search["a"]["held_out"] if repeated_a is None else None
            confirmation = evaluate(repeated_a or a, repeated_b, snapshots[2], snapshots[3], expected, confirmation=True, cached_a=cache)
            result.update(confirmation=confirmation, keep=not confirmation["reasons"], reasons=confirmation["reasons"],
                          decision="rejected" if confirmation["reasons"] else "keep")
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Supply complete dev/smoke rounds at the same effort. The initial search needs at least two rounds per side. "
        "A final keep requires clean timing and a fresh B block. Five frozen A rounds can be reused for confirmation."
    ))
    parser.add_argument("--history", type=Path, default=ROOT / "history", help="directory for round ids and bare JSON filenames")
    parser.add_argument("--effort", choices=("low", "high"), required=True)
    parser.add_argument("--gateway-only", action="store_true", help="exploratory acceptance and token comparison without timing")
    parser.add_argument("--artifacts", type=Path, help="explicit root for selected dev-id bundles")
    for side, role in (("a", "control"), ("b", "candidate")):
        parser.add_argument(f"--{side}", nargs="+", required=True, metavar="JSON_OR_ROUND_ID", help=f"initial {role} rounds")
        parser.add_argument(f"--{side}-bundles", nargs="+", type=Path, metavar="DIR", help=f"explicit {role} dev directories")
        parser.add_argument(f"--repeat-{side}", nargs="+", metavar="JSON_OR_ROUND_ID", help=f"fresh {role} rounds")
        parser.add_argument(f"--repeat-{side}-bundles", nargs="+", type=Path, metavar="DIR", help=f"explicit fresh {role} dev directories")
    options = parser.parse_args()
    try:
        result, exit_code = analyse(options), 0
    except ComparisonError as error:
        result = {"mode": "gateway_token_only" if options.gateway_only else "strict", "effort": options.effort,
                  "decision": "unavailable", "keep": False, "reasons": [str(error)]}
        exit_code = 2
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
