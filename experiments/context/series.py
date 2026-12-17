"""Classify measurement conditions independently of model quality."""
import argparse
from collections import defaultdict
from pathlib import Path
import time
import uuid


def gateway_isolated(run):
    """Use only for a separate sensitivity analysis, never for timing."""
    if (not run.get("tasks") or run.get("context") != 1048576 or
            run.get("settings", {}).get("initial_server_paused") is not False):
        return False
    for task in run["tasks"]:
        metrics = task.get("metrics") or {}
        turns = metrics.get("turns")
        if (not turns or metrics.get("errors") or metrics.get("timeouts") or
                any(metrics.get(k) for k in ("gateway_overlap", "gateway_restart", "gateway_unverified")) or
                (task.get("host") or {}).get("gateway_completions") != turns):
            return False
    return True


def classify(run):
    if not run.get("tasks") or run.get("context") != 1048576:
        return "invalid"
    preflight = (run.get("host_preflight") or {}).get("status")
    if preflight == "busy":
        return "contended"
    unknown = preflight != "ready"
    for task in run["tasks"]:
        metrics = task.get("metrics") or {}
        host = task.get("host") or {}
        turns = metrics.get("turns")
        if not turns or metrics.get("errors") or metrics.get("timeouts"):
            return "invalid"
        if metrics.get("gateway_overlap"):
            return "contended"
        if metrics.get("gateway_restart"):
            return "invalid"
        if metrics.get("gateway_unverified"):
            unknown = True
        count = host.get("gateway_completions")
        if (count is not None and count > turns) or (host.get("memory_pressure_peak") or 0) > 1:
            return "contended"
        if count != turns or not host.get("samples") or host.get("memory_pressure_peak") is None:
            unknown = True
    if (run.get("settings") or {}).get("initial_server_paused"):
        return "invalid"
    return "unknown" if unknown else "clean"


def collect(args, clock=time.time):
    import run
    counts = defaultdict(int)
    destination = args.history.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    for i in range(args.attempts):
        levels = [args.effort] if args.effort != "both" else ["low", "high"][::1 if i % 2 == 0 else -1]
        pairs = {s: "pair-" + uuid.uuid4().hex for s in run.SUITES}
        round_id = "round-" + uuid.uuid4().hex
        for level in levels:
            if counts[level] >= args.clean:
                continue
            statuses = []
            for suite in run.SUITES:
                if clock() >= args.until:
                    return 2
                profile = "classic" if suite == "smoke" and args.harness == run.DEFAULT_DEV_PROFILE else args.harness
                print(f"{profile} {level} {suite} attempt {i + 1}", flush=True)
                result, products = run.measure_profile(args.tunnel, profile, suite, level)
                result["round_id"] = round_id
                if len(levels) == 2:
                    result["pair_id"] = pairs[suite]
                status = classify(result)
                statuses.append(status)
                path = run._save_result(result, destination, args.output.resolve(), products)
                print(path.name, status, flush=True)
            if all(s == "clean" for s in statuses):
                counts[level] += 1
            print("clean", dict(counts), flush=True)
        if all(counts[level] >= args.clean for level in levels):
            return 0
    return 1


if __name__ == "__main__":
    import run
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tunnel", required=True)
    parser.add_argument("--harness", choices=(*run.HARNESS_PROFILES, run.DEFAULT_DEV_PROFILE), default=run.DEFAULT_DEV_PROFILE)
    parser.add_argument("--effort", choices=("low", "high", "both"), default="both")
    parser.add_argument("--clean", type=int, default=5)
    parser.add_argument("--attempts", type=int, default=10)
    parser.add_argument("--history", type=Path, default=run.ROOT / "history")
    parser.add_argument("--output", type=Path, default=run.ROOT / "report.html")
    parser.add_argument("--until", type=float, default=float("inf"), help="stop scheduling after Unix timestamp")
    options = parser.parse_args()
    if not run.IDENTIFIER.fullmatch(options.tunnel) or not 0 < options.clean <= options.attempts:
        parser.error("check tunnel name and clean/attempt counts")
    raise SystemExit(collect(options))
