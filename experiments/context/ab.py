#!/usr/bin/env python3
"""Collect counterbalanced clean A/B pairs and compare their local results."""

import argparse
from contextlib import redirect_stdout
from datetime import datetime
import json
import math
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import compare
import run
import series


STATE_ROOT = run.PROJECT / ".state" / "ab"


def deadline(value):
    try:
        try:
            result = float(value)
        except ValueError:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.utcoffset() is None:
                raise ValueError
            result = parsed.timestamp()
        if not math.isfinite(result) or result <= 0:
            raise ValueError
        return result
    except (ValueError, OverflowError, OSError):
        raise argparse.ArgumentTypeError("use a Unix timestamp or an ISO timestamp with an offset") from None


def error_reason(error):
    return str(error) if isinstance(error, (compare.ComparisonError, run.RunError)) else type(error).__name__


def measure_pair(options, history, index, clock):
    order = ("a", "b") if index % 2 == 0 else ("b", "a")
    pair = {"id": f"ab-pair-{uuid4().hex}", "order": order, "status": "incomplete", "reasons": [], "sides": {}}
    measurements = {side: {} for side in order}
    for side in order:
        harness = getattr(options, side)
        pair["sides"][side] = side_result = {"harness": harness, "round_id": f"round-{uuid4().hex}", "runs": []}
        for suite in run.SUITES:
            if clock() >= options.until:
                pair["reasons"].append("Deadline reached before scheduling the next suite.")
                return pair, None, "deadline"
            print(f"Pair {index + 1}/{options.attempts} · {side.upper()} {harness} {suite}", file=sys.stderr, flush=True)
            try:
                result, products = run.measure(options.tunnel, harness, suite, options.effort)
            except (OSError, run.RunError, ValueError) as error:
                pair["reasons"].append(f"{side}/{suite} measurement failed · {error_reason(error)}")
                return pair, None, None
            result.update(round_id=side_result["round_id"], ab_pair_id=pair["id"])
            try:
                destination = run._save_result(result, history, products=products)
            except (OSError, run.RunError, ValueError) as error:
                pair["reasons"].append(f"{side}/{suite} result could not be saved · {error_reason(error)}")
                return pair, None, "persistence_failed"
            status = series.classify(result)
            side_result["runs"].append({"suite": suite, "id": result["id"], "file": destination.name, "status": status})
            measurements[side][suite] = result
            if status != "clean":
                pair["reasons"].append(f"{side}/{suite} status · {status}")
    return pair, measurements, None


def collect(options, *, clock=time.time, state_root=STATE_ROOT):
    collection = state_root / f"ab-{uuid4().hex}"
    collection.mkdir(parents=True, mode=0o700)
    history = options.history.resolve() if options.history else collection / "history"
    artifacts = history.parent / "artifacts"
    summary_path = collection / "summary.json"
    attempts, accepted = [], {"a": [], "b": []}
    stop_reason = "attempts_exhausted"
    for index in range(options.attempts):
        if clock() >= options.until:
            stop_reason = "deadline"
            break
        pair, measurements, stopped = measure_pair(options, history, index, clock)
        attempts.append(pair)
        if stopped:
            stop_reason = stopped
            break
        if measurements is None:
            continue
        if not pair["reasons"]:
            try:
                candidate = {side: {suite: compare.run_metadata(item, options.effort, False)
                                    for suite, item in results.items()} for side, results in measurements.items()}
                compare.validate_matching([accepted[side] + [candidate[side]] for side in ("a", "b")])
            except compare.ComparisonError as error:
                pair["reasons"].append(error_reason(error))
            else:
                for side in ("a", "b"):
                    accepted[side].append(candidate[side])
        pair["status"] = "rejected" if pair["reasons"] else "accepted"
        if len(accepted["a"]) >= options.rounds:
            stop_reason = "target_reached"
            break

    count = len(accepted["a"])
    rounds = {side: [members["dev"]["round_id"] for members in side_rounds] for side, side_rounds in accepted.items()}
    warnings = []
    if count < options.rounds:
        warnings.append(f"Collected {count} of {options.rounds} requested clean pairs · {stop_reason}.")
    if len(attempts) > count:
        warnings.append(f"Excluded {len(attempts) - count} attempted pair(s) · see attempt reasons.")
    a_first = sum(pair["order"][0] == "a" for pair in attempts if pair["status"] == "accepted")
    if abs(a_first - (count - a_first)) > 1:
        warnings.append(f"Accepted order is imbalanced · A first {a_first}, B first {count - a_first}.")
    if count >= 2:
        arguments = SimpleNamespace(a=rounds["a"], b=rounds["b"], history=history, effort=options.effort,
                                    artifacts=artifacts, gateway_only=False, a_bundles=None, b_bundles=None,
                                    repeat_a=None, repeat_b=None, repeat_a_bundles=None, repeat_b_bundles=None)
        try:
            comparison = compare.analyse(arguments)
        except compare.ComparisonError as error:
            comparison = {"decision": "unavailable", "keep": False, "reasons": [error_reason(error)]}
    else:
        comparison = {"decision": "unavailable", "keep": False, "reasons": ["Comparison needs two complete clean pairs."]}
    result = {"collection": collection.name, "history": str(history), "artifacts": str(artifacts),
              "summary": str(summary_path), "effort": options.effort, "harnesses": {"a": options.a, "b": options.b},
              "requested_pairs": options.rounds, "clean_pairs": count, "stop_reason": stop_reason,
              "selected_rounds": rounds, "attempts": attempts, "warnings": warnings, "comparison": comparison}
    staged = summary_path.with_suffix(".tmp")
    staged.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    staged.replace(summary_path)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tunnel", required=True, help="VS Term tunnel name")
    parser.add_argument("--a", choices=run.HARNESS_PROFILES, required=True, help="control harness")
    parser.add_argument("--b", choices=run.HARNESS_PROFILES, required=True, help="candidate harness")
    parser.add_argument("--effort", choices=("low", "high"), default="low")
    parser.add_argument("--rounds", type=int, default=2, help="target clean A/B pairs (default: 2)")
    parser.add_argument("--attempts", type=int, default=4, help="maximum attempted A/B pairs (default: 4)")
    parser.add_argument("--until", type=deadline, required=True, help="deadline for scheduling new suites, Unix time or ISO with offset")
    parser.add_argument("--history", type=Path, help="local run destination (default: new ignored .state collection)")
    options = parser.parse_args()
    if not run.IDENTIFIER.fullmatch(options.tunnel):
        parser.error("--tunnel must be a VS Term tunnel name")
    if not 2 <= options.rounds <= options.attempts:
        parser.error("require 2 <= rounds <= attempts")
    try:
        with redirect_stdout(sys.stderr):
            result = collect(options)
    except OSError as error:
        parser.exit(2, f"Could not save the local A/B summary · {type(error).__name__}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    if result["stop_reason"] != "target_reached":
        return 1
    return 2 if result["comparison"]["decision"] == "unavailable" else 0


if __name__ == "__main__":
    sys.exit(main())
