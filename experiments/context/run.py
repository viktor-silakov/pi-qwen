#!/usr/bin/env python3
"""Run complete 1M context benchmarks through VS Term and update local history."""

import argparse
import fcntl
from hashlib import sha256
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from uuid import uuid4

from tasks import TASKS


ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parents[1]
FAILED = PROJECT / ".state" / "failed"
CONTEXT = 1_048_576
SUITES = ("dev", "smoke")
DEFAULT_DEV_PROFILE = "adaptive-auto"
WORKING_CONTEXT = "working-context.mjs"
PROJECTION_MODULES = {
    "working": WORKING_CONTEXT,
    "working-v2": "working-v2.mjs",
    "adaptive": "adaptive-context.mjs",
}
HARNESS_PROFILES = ("classic", "state", "guided", *PROJECTION_MODULES)
MAX_PI_TIMEOUT = 600
MAX_RESULT_BYTES = 256 * 1024
MAX_ARTIFACT_FILE_BYTES = 128 * 1024
MAX_ARTIFACT_TOTAL_BYTES = 512 * 1024
MAX_BUNDLE_BYTES = 4 * 1024 * 1024
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+:-]{0,95}(?:/[A-Za-z0-9][A-Za-z0-9_.+:-]{0,95})?")
METRICS = {
    "seconds", "input", "output", "cache_read", "cache_write", "total_tokens",
    "turns", "tool_calls", "tool_errors", "refusals", "errors", "timeouts",
}
SAFE_TEXT = re.compile(r"[A-Za-z0-9 .,_:;()+%-]{0,160}")
CONTROL_BYTES = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
ARTIFACT_SUFFIXES = {".py", ".md", ".txt", ".json", ".jsonl"}
HOST_FIELDS = {
    "cpu_avg_pct", "cpu_peak_pct", "gpu_avg_pct", "gpu_peak_pct",
    "load1_peak", "swap_peak_mb", "swap_growth_mb", "memory_pressure_peak", "gateway_completions",
}
CONTEXT_METRICS = (
    "tool_output_bytes", "duplicate_tool_output_bytes", "repeated_reads", "unchanged_reads",
    "peak_input_tokens", "context_growth_tokens", "replay_input_tokens",
)
HOST_PREFLIGHT_SETTINGS = {
    "host_preflight_max_seconds": 15,
    "host_preflight_cpu_limit_pct": 80,
    "host_preflight_gpu_limit_pct": 50,
    "host_preflight_pressure_limit": 1,
}
HOST_PREFLIGHT_MESSAGES = {
    "Host preflight is waiting for load to fall.",
    "Host preflight completed.",
    "Host preflight reached its wait limit.",
    "Host preflight measurements were unavailable.",
}
HOST_PREFLIGHT_SCRIPT = f"""
import ctypes
import json
from pathlib import Path
import runpy
import time

from bench import read_host_sample, summarize_host

def sample():
    try:
        return read_host_sample()
    except (OSError, ctypes.ArgumentError):
        return (None,) * 5

policy = {HOST_PREFLIGHT_SETTINGS!r}
start = time.monotonic()
deadline = start + policy["host_preflight_max_seconds"]
previous = sample()
samples = 1
waiting = False
while True:
    time.sleep(max(0, min(2, deadline - time.monotonic())))
    current = sample()
    samples += 1
    host = summarize_host([previous, current])
    cpu = host["cpu_avg_pct"]
    gpu = current[4]
    pressure = current[3]
    readings = (
        (cpu, policy["host_preflight_cpu_limit_pct"]),
        (gpu, policy["host_preflight_gpu_limit_pct"]),
        (pressure, policy["host_preflight_pressure_limit"]),
    )
    busy = any(value is not None and value > limit for value, limit in readings)
    if not busy:
        status = "unavailable" if any(value is None for value, _ in readings) else "ready"
        break
    if time.monotonic() >= deadline:
        status = "busy"
        break
    if not waiting:
        print("Host preflight is waiting for load to fall.", flush=True)
        waiting = True
    previous = current
messages = {{
    "ready": "Host preflight completed.",
    "busy": "Host preflight reached its wait limit.",
    "unavailable": "Host preflight measurements were unavailable.",
}}
print(messages[status], flush=True)
Path("preflight.json").write_text(json.dumps(dict(
    status=status, samples=samples, seconds=round(time.monotonic() - start, 3),
    cpu_pct=cpu, gpu_pct=gpu, memory_pressure=pressure,
)), encoding="utf-8")
runpy.run_path("bench.py", run_name="__main__")
"""
PROGRESS_LINES = {
    "Another benchmark is running on this host.",
    "Gateway context is not 1048576.",
    "Gateway does not advertise the expected model variant.",
    "Gateway memory changed during the benchmark.",
    "The remote wrapper must already be initialized.",
    "Pi reported an unexpected assistant provider or model.",
    "The working context hook did not report valid counters.",
    "The working context hook failed in Pi.",
    "Run on macOS with the remote Pi wrapper and sandbox-exec installed.",
    "The wrapper's pinned Pi installation was not found.",
} | HOST_PREFLIGHT_MESSAGES
SANDBOX_ERROR = re.compile(r"Generated-program sandbox self-test failed \(-?[0-9]{1,3}\)\.")


class RunError(Exception):
    pass


def _require(condition, field):
    if not condition:
        raise RunError(f"Invalid benchmark result field {field}.")


def _mapping(value, field):
    _require(isinstance(value, dict), field)
    return value


def _matches(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _suite_tasks(suite):
    if suite == "dev":
        from dev_tasks import TASKS as dev_tasks
        return dev_tasks
    return TASKS


def _context_metrics(value):
    record = _mapping(value, "context metrics")
    inputs = record.get("input_by_turn")
    _require(
        isinstance(inputs, list) and all(type(count) is int and count >= 0 for count in inputs),
        "context input by turn",
    )
    public = {"input_by_turn": inputs}
    for field in CONTEXT_METRICS:
        count = record.get(field)
        _require(type(count) is int and count >= 0, f"context {field}")
        public[field] = count
    return public


def _host_preflight(value):
    record = _mapping(value, "host preflight")
    status = record.get("status")
    _require(status in ("ready", "busy", "unavailable"), "host preflight status")
    samples = record.get("samples")
    _require(type(samples) is int and samples >= 0, "host preflight samples")
    seconds = record.get("seconds")
    _require(type(seconds) in (int, float) and 0 <= seconds < math.inf, "host preflight seconds")
    public = {"status": status, "samples": samples, "seconds": seconds}
    for field in ("cpu_pct", "gpu_pct"):
        _require(field in record, f"host preflight {field}")
        reading = record[field]
        _require(reading is None or (type(reading) in (int, float) and 0 <= reading <= 100),
                 f"host preflight {field}")
        public[field] = reading
    _require("memory_pressure" in record, "host preflight memory pressure")
    pressure = record["memory_pressure"]
    _require(pressure is None or (type(pressure) is int and pressure in (1, 2, 4)), "host preflight memory pressure")
    public["memory_pressure"] = pressure
    return public


def validate_result(result, harness, suite="smoke", effort=None):
    """Check the structured result before allowing it into public history."""
    result = _mapping(result, "result")
    _require(_matches(result.get("id"), IDENTIFIER), "id")
    _require(type(result.get("context")) is int and result["context"] == CONTEXT, "context")
    _require(result.get("harness") == harness, "harness")
    _require(result.get("suite", "smoke") == suite, "suite")
    for field in ("model", "fork"):
        _require(_matches(result.get(field), LABEL), field)

    try:
        raw_timestamp = result["timestamp"]
        if raw_timestamp.endswith("Z"):
            raw_timestamp = raw_timestamp[:-1] + "+00:00"
        timestamp = datetime.fromisoformat(raw_timestamp)
        valid_timestamp = timestamp.utcoffset() == timedelta(0)
    except (AttributeError, KeyError, TypeError, ValueError):
        valid_timestamp = False
    _require(valid_timestamp, "timestamp")

    settings = _mapping(result.get("settings"), "settings")
    if effort is not None:
        _require(settings.get("effort") == effort, "settings.effort")
    for key, value in settings.items():
        _require(_matches(key, IDENTIFIER), "settings key")
        _require(
            value is None
            or type(value) in (bool, int)
            or (type(value) is float and math.isfinite(value))
            or _matches(value, SAFE_TEXT),
            "settings value",
        )

    rows = result.get("tasks")
    tasks = _suite_tasks(suite)
    _require(isinstance(rows, list) and len(rows) == len(tasks), "tasks")
    seen = set()
    public_rows = []
    for row in rows:
        row = _mapping(row, "task")
        slug = row.get("id")
        _require(isinstance(slug, str) and slug in tasks and slug not in seen, "task id")
        seen.add(slug)
        _require(row.get("version") == tasks[slug]["version"], "task version")
        _require(type(row.get("passed")) is bool, "task passed")
        _require(_matches(row.get("error"), SAFE_TEXT), "task error")

        metrics = _mapping(row.get("metrics"), "metrics")
        _require(METRICS <= metrics.keys(), "metrics")
        for metric, value in metrics.items():
            _require(_matches(metric, IDENTIFIER), "metric name")
            if metric == "seconds":
                _require(type(value) in (int, float) and 0 <= value < math.inf, "metric seconds")
            else:
                _require(type(value) is int and value >= 0, "metric count")
        if harness in PROJECTION_MODULES:
            calls = metrics.get("projection_calls")
            changes = metrics.get("projection_changes")
            _require(calls is not None and changes is not None and
                     calls >= max(1, metrics["turns"]) and changes <= calls, "projection counters")

        tools = _mapping(row.get("tools"), "tools")
        for name, count in tools.items():
            _require(_matches(name, IDENTIFIER) and type(count) is int and count >= 0, "tool count")

        checks = row.get("checks")
        _require(isinstance(checks, list), "checks")
        check_names = set()
        for check in checks:
            check = _mapping(check, "check")
            name = check.get("name")
            _require(_matches(name, IDENTIFIER) and name not in check_names, "check name")
            check_names.add(name)
            _require(type(check.get("passed")) is bool, "check passed")
            _require(_matches(check.get("error"), SAFE_TEXT), "check error")
        if row["passed"]:
            _require(bool(checks) and all(check["passed"] for check in checks), "task passed")
        public_row = {
            **{key: row[key] for key in ("id", "version", "passed", "metrics", "tools", "error")},
            "checks": [{key: check[key] for key in ("name", "passed", "error")} for check in checks],
        }
        if "context_metrics" in row:
            public_row["context_metrics"] = _context_metrics(row["context_metrics"])
        if "host" in row:
            host = _mapping(row["host"], "host")
            samples = host.get("samples")
            _require(type(samples) is int and samples >= 0, "host samples")
            public_row["host"] = {"samples": samples}
            for field in HOST_FIELDS.intersection(host):
                value = host[field]
                if field == "gateway_completions":
                    _require(value is None or type(value) is int, "host gateway count")
                limit = 100 if field.endswith("_pct") else math.inf
                _require(value is None or (
                    type(value) in (float, int) and 0 <= value <= limit and value < math.inf
                ), "host metric")
                public_row["host"][field] = value
        if "stages" in row:
            stages = row["stages"]
            _require(isinstance(stages, list) and len(stages) <= 32, "stages")
            names = set()
            public_row["stages"] = []
            for stage in stages:
                stage = _mapping(stage, "stage")
                name = stage.get("name")
                _require(_matches(name, IDENTIFIER) and name not in names, "stage name")
                names.add(name)
                _require("passed" in stage and (stage["passed"] is None or type(stage["passed"]) is bool), "stage passed")
                public_row["stages"].append({"name": name, "passed": stage["passed"]})
        public_rows.append(public_row)

    public = {key: result[key] for key in ("id", "timestamp", "model", "fork", "harness", "context", "settings")}
    if "host_preflight" in result:
        public["host_preflight"] = _host_preflight(result["host_preflight"])
    for field in ("pair_id", "round_id"):
        if field in result:
            _require(_matches(result[field], IDENTIFIER), field)
            public[field] = result[field]
    public["suite"] = suite
    public["tasks"] = public_rows
    return public


def _execute(arguments, operation, *, progress=False, suite="smoke", browser_request=None):
    if progress:
        progress_lines = PROGRESS_LINES | {
            message for slug in _suite_tasks(suite)
            for message in (f"Running {slug}", f"{slug}: passed", f"{slug}: failed")
        }
        with subprocess.Popen(
            arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, errors="replace",
        ) as process:
            assert process.stdout is not None
            for line in process.stdout:
                line = line.strip()
                if browser_request is not None and line.startswith("BROWSER_REQUEST "):
                    browser_request(line)
                if line in progress_lines or SANDBOX_ERROR.fullmatch(line):
                    print(line, flush=True)
            returncode = process.wait()
    else:
        completed = subprocess.run(
            arguments,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        returncode = completed.returncode
    if returncode:
        raise RunError(f"{operation} failed (exit {returncode}).")


def _remote(tunnel, command, operation, **options):
    _execute(["vsterm", "run", tunnel, "--", command], operation, **options)


def _read_json(path, limit, kind):
    with path.open("rb") as source:
        data = source.read(limit + 1)
    _require(len(data) <= limit, f"{kind} size")
    try:
        return json.loads(data)
    except (UnicodeError, ValueError, RecursionError):
        raise RunError(f"Benchmark {kind} is invalid JSON.") from None


def _read_result(path, harness, suite, effort):
    return validate_result(_read_json(path, MAX_RESULT_BYTES, "result"), harness, suite, effort)


def _read_artifacts(path, result):
    bundle = _mapping(_read_json(path, MAX_BUNDLE_BYTES, "artifacts"), "artifacts")
    _require(bundle.get("id") == result["id"], "artifacts id")
    products = _mapping(bundle.get("tasks"), "artifacts tasks")
    tasks = _suite_tasks(result["suite"])
    total_bytes = 0
    verified = {}
    for slug, files in products.items():
        _require(slug in tasks, "artifacts task")
        descriptor = tasks[slug]
        allowlist = set(descriptor["artifacts"])
        for name, content in _mapping(files, "artifacts files").items():
            relative = PurePosixPath(name)
            _require(name in allowlist and name == relative.as_posix() and len(relative.parts) <= 8
                     and all(_matches(part, IDENTIFIER) for part in relative.parts)
                     and relative.suffix in ARTIFACT_SUFFIXES, "artifact filename")
            _require(isinstance(content, str) and not CONTROL_BYTES.search(content), "artifact text")
            if (slug, name) == ("browser-report", "browser-patches.json"):
                try:
                    _require(isinstance(json.loads(content), list), "browser patches")
                except (ValueError, RecursionError):
                    raise RunError("Invalid browser patches.") from None
            elif name not in descriptor["writable"]:
                _require(content == descriptor["files"].get(name), "artifact fixture")
            try:
                payload = content.encode("utf-8")
            except UnicodeError:
                raise RunError("Invalid benchmark result field artifact text.") from None
            total_bytes += len(payload)
            _require(len(payload) <= MAX_ARTIFACT_FILE_BYTES and total_bytes <= MAX_ARTIFACT_TOTAL_BYTES, "artifact size")
            verified.setdefault(slug, {})[name] = payload
    return verified


def _store_artifacts(root, run_id, products):
    root.mkdir(parents=True, exist_ok=True)
    destination = root / run_id
    with tempfile.TemporaryDirectory(prefix=".context-", dir=root) as temporary:
        staged = Path(temporary) / "products"
        staged.mkdir(mode=0o700)
        for slug, files in products.items():
            for name, content in files.items():
                output = staged / slug / name
                output.parent.mkdir(parents=True, exist_ok=True)
                descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(content)
        if os.path.lexists(destination):
            raise RunError("Benchmark artifact directory already exists.")
        staged.rename(destination)
    return destination


def _save_result(result, history, report=None, products=None):
    history.mkdir(parents=True, exist_ok=True)
    destination = history / f"{result['id']}.json"
    directory = os.open(history, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        if os.path.lexists(destination):
            raise RunError("Benchmark result ID already exists in history.")
        document = result
        if products:
            tasks = []
            for row in result["tasks"]:
                files = products.get(row["id"], {})
                published = {**row, "artifacts": sorted(files)}
                if result["suite"] == "dev" and "main.py" in files:
                    published["main_py_sha256"] = sha256(files["main.py"]).hexdigest()
                tasks.append(published)
            document = {**result, "tasks": tasks}
        with tempfile.TemporaryDirectory(prefix=".context-", dir=history) as temporary:
            staged = Path(temporary) / destination.name
            staged.write_text(json.dumps(document, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            artifacts = _store_artifacts(history.parent / "artifacts", result["id"], products) if products else None
            try:
                os.link(staged, destination)
            except OSError as error:
                if artifacts is not None:
                    shutil.rmtree(artifacts)
                if isinstance(error, FileExistsError):
                    raise RunError("Benchmark result ID already exists in history.") from None
                raise
        if report is not None:
            _execute(
                [sys.executable, str(ROOT / "report.py"), "--history", str(history), "--output", str(report)],
                "Regenerating the report",
            )
    finally:
        os.close(directory)
    return destination


def _browser_request_handler(tunnel, remote_path, task):
    from bridge import respond_to_check

    version = task.get("version", "")
    match = re.search(r"\.seed([0-9]{1,2})$", version) if isinstance(version, str) else None
    if not match:
        raise RunError("Auto-check browser tasks require a version with a browser seed.")
    seed = int(match[1])
    return lambda line: respond_to_check(line, tunnel, remote_path, seed)


def measure(tunnel, harness, suite, effort="low", *, auto_check=False, pi_timeout=None):
    if harness not in HARNESS_PROFILES:
        raise RunError("Unknown benchmark harness.")
    if auto_check and (harness not in ("classic", "adaptive") or suite != "dev"):
        raise RunError("--auto-check requires classic development or adaptive development.")
    if pi_timeout is not None and (type(pi_timeout) is not int or not 1 <= pi_timeout <= MAX_PI_TIMEOUT):
        raise RunError("The Pi timeout must be between 1 and 600 seconds.")
    module = PROJECTION_MODULES.get(harness)
    if module and not all((PROJECT / name).is_file() for name in (WORKING_CONTEXT, module)):
        raise RunError("The context projection extension is missing.")
    remote_path = f"/tmp/pi-qwen-context-{uuid4().hex}"
    remote = f"{tunnel}:{remote_path}"
    browser_request = None
    if auto_check:
        browser_task = _suite_tasks(suite).get("browser-report")
        if browser_task is not None:
            browser_request = _browser_request_handler(tunnel, remote_path, browser_task)
    _remote(tunnel, f"umask 077 && mkdir {shlex.quote(remote_path)}", "Creating remote workspace")
    try:
        uploads = {name: ROOT / name for name in ("bench.py", "tasks.py")}
        arguments = ["python3", "-c", HOST_PREFLIGHT_SCRIPT, "--output", "result.json", "--suite", suite, "--effort", effort]
        if auto_check:
            arguments.append("--auto-check")
            if browser_request is not None:
                uploads["bridge.py"] = ROOT / "bridge.py"
        if suite == "dev":
            uploads["dev_tasks.py"] = ROOT / "dev_tasks.py"
            arguments.extend(("--artifacts-output", "artifacts.json"))
        if harness in ("state", "guided"):
            for name in ("step-state.ts", "step-context.mjs"):
                uploads[name] = PROJECT / name
            arguments.extend(("--extension", "step-state.ts"))
        if harness == "guided":
            uploads["guided.ts"] = ROOT / "guided.ts"
            arguments.extend(("--guidance", "guided.ts"))
        if module:
            uploads[WORKING_CONTEXT] = PROJECT / WORKING_CONTEXT
            uploads[module] = PROJECT / module
            arguments.extend(("--working-context", module))
        if pi_timeout is not None:
            arguments.extend(("--pi-timeout", str(pi_timeout)))
        for name, source in uploads.items():
            _execute(["vsterm", "cp", str(source), f"{remote}/{name}"], f"Uploading {name}")
        command = f"cd {shlex.quote(remote_path)} && {shlex.join(arguments)}"
        progress_options = {"browser_request": browser_request} if browser_request is not None else {}
        _remote(tunnel, command, "Running the remote benchmark", progress=True, suite=suite, **progress_options)
        temporary = Path(tempfile.mkdtemp(prefix="pi-qwen-context-"))
        result_path = temporary / "result.json"
        keep_result = False
        try:
            _execute(
                ["vsterm", "cp", f"{remote}/result.json", str(result_path)],
                "Downloading benchmark result",
            )
            try:
                result = _read_result(result_path, harness, suite, effort)
                if pi_timeout is not None:
                    _require(result["settings"].get("pi_timeout_seconds") == pi_timeout, "settings.pi_timeout_seconds")
                if auto_check:
                    _require(result["settings"].get("auto_check") is True, "settings.auto_check")
                    for task in result["tasks"]:
                        checks = task["metrics"].get("auto_checks")
                        stops = task["metrics"].get("auto_stops")
                        _require(type(checks) is int and type(stops) is int and 0 <= stops <= min(1, checks),
                                 "automatic verification counters")
            except RunError as error:
                keep_result = True
                raise RunError(f"{error} Unvalidated result retained at {result_path}.") from None
            preflight_path = temporary / "preflight.json"
            try:
                _execute(
                    ["vsterm", "cp", f"{remote}/preflight.json", str(preflight_path)],
                    "Downloading host preflight result",
                )
                result["host_preflight"] = _host_preflight(_read_json(preflight_path, 4096, "host preflight"))
            except (OSError, RunError):
                print("Host preflight observations could not be recovered.", file=sys.stderr, flush=True)
                result["host_preflight"] = {
                    "status": "unavailable", "samples": 0, "seconds": 0,
                    "cpu_pct": None, "gpu_pct": None, "memory_pressure": None,
                }
            result["settings"] = {**result["settings"], **HOST_PREFLIGHT_SETTINGS}
            products = {}
            if suite == "dev":
                artifact_path = temporary / "artifacts.json"
                try:
                    _execute(
                        ["vsterm", "cp", f"{remote}/artifacts.json", str(artifact_path)],
                        "Downloading benchmark artifacts",
                    )
                    products = _read_artifacts(artifact_path, result)
                except (OSError, RunError):
                    result["artifact_transfer"] = "unavailable"
                    print("Dev artifacts could not be recovered. The validated result will be retained.",
                          file=sys.stderr, flush=True)
                else:
                    result["artifact_transfer"] = "complete"
        finally:
            if not keep_result:
                shutil.rmtree(temporary)
        return result, products
    finally:
        failed = sys.exc_info()[0] is not None
        try:
            _remote(tunnel, f"rm -rf {shlex.quote(remote_path)}", "Removing remote workspace")
        except (OSError, RunError):
            if not failed:
                print("Could not remove temporary remote workspace.", file=sys.stderr)


def _measurements(suites, effort, repeat):
    for index in range(repeat):
        round_metadata = {"round_id": f"round-{uuid4().hex}"} if len(suites) > 1 else {}
        levels = (effort,)
        pair_ids = {}
        if effort == "both":
            pair_ids = {suite: f"pair-{uuid4().hex}" for suite in suites}
            levels = ("low", "high") if index % 2 == 0 else ("high", "low")
        for level in levels:
            for suite in suites:
                metadata = dict(round_metadata)
                if suite in pair_ids:
                    metadata["pair_id"] = pair_ids[suite]
                yield suite, level, metadata


def measure_profile(tunnel, profile, suite, effort, *, auto_check=False):
    if profile is None:
        profile = DEFAULT_DEV_PROFILE if suite == "dev" and not auto_check else "classic"
    elif profile == DEFAULT_DEV_PROFILE and suite == "smoke":
        profile = "classic"
    harness = "adaptive" if profile == DEFAULT_DEV_PROFILE else profile
    auto_check = auto_check or profile == DEFAULT_DEV_PROFILE
    kwargs = {"auto_check": True} if auto_check else {}
    result, products = measure(tunnel, harness, suite, effort, **kwargs)
    if auto_check:
        result["harness"] = DEFAULT_DEV_PROFILE if harness == "adaptive" else "auto"
    return result, products


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tunnel", required=True, help="VS Term tunnel name")
    parser.add_argument("--repeat", type=int, default=1, help="number of rounds with the selected suites and efforts")
    parser.add_argument("--harness", choices=(*HARNESS_PROFILES, DEFAULT_DEV_PROFILE),
                        help="Defaults to adaptive-auto for dev and classic for smoke")
    parser.add_argument("--auto-check", action="store_true",
                        help="Stop after verified readiness in development (classic if no harness is selected)")
    parser.add_argument("--suite", choices=(*SUITES, "all"), default="dev", help="task suite (default: dev)")
    parser.add_argument("--effort", choices=("low", "high", "both"), default="low")
    parser.add_argument("--history", type=Path, default=ROOT / "history")
    parser.add_argument("--output", type=Path, default=ROOT / "report.html")
    options = parser.parse_args()
    if not _matches(options.tunnel, IDENTIFIER):
        parser.error("--tunnel must be a VS Term tunnel name")
    if options.auto_check and (options.suite != "dev" or
                               options.harness not in (None, "classic", "adaptive", DEFAULT_DEV_PROFILE)):
        parser.error("--auto-check requires classic or adaptive development")
    if options.harness == DEFAULT_DEV_PROFILE and options.suite == "smoke":
        parser.error("adaptive-auto is available for development only")
    if options.repeat < 1:
        parser.error("--repeat must be positive")
    suites = SUITES if options.suite == "all" else (options.suite,)
    total = options.repeat * len(suites) * (2 if options.effort == "both" else 1)
    failed = False
    try:
        for index, (suite, effort, metadata) in enumerate(_measurements(suites, options.effort, options.repeat), 1):
            print(f"Running 1M benchmark {index}/{total} ({suite}, {effort} effort)", flush=True)
            result, products = measure_profile(options.tunnel, options.harness, suite, effort,
                                               auto_check=options.auto_check)
            result.update(metadata)
            if all(row["metrics"]["turns"] == 0 for row in result["tasks"]):
                destination = _save_result(result, FAILED)
                print(
                    f"No model responses. Saved {destination.name} to .state/failed outside benchmark history.",
                    file=sys.stderr,
                    flush=True,
                )
                failed = True
                continue
            destination = _save_result(result, options.history.resolve(), options.output.resolve(), products)
            print(f"Saved {destination.name} and regenerated the report.", flush=True)
    except (OSError, RunError, ValueError) as exc:
        message = str(exc) if isinstance(exc, RunError) else type(exc).__name__
        print(message, file=sys.stderr)
        return 1
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
