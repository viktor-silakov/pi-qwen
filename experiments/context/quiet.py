#!/usr/bin/env python3
"""Wait for three consecutive quiet samples on a Pi gateway host."""

import argparse
import base64
import ctypes
import fcntl
import inspect
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
import zlib


def benchmark_idle(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
    finally:
        os.close(descriptor)


def warm_snapshot(status, context, memory):
    generation = status.get("generation")
    if (status.get("active") is False and status.get("ready") is True and status.get("paused") is False
            and status.get("context") == context and status.get("memory") == memory
            and type(generation) is int and generation >= 0):
        return context, memory, generation
    return None


def read_sample(bench):
    try:
        return bench["read_host_sample"]()
    except (OSError, ctypes.ArgumentError):
        return (None,) * 5


def wait_for_window(bench, limits, timeout, memory):
    deadline = time.monotonic() + timeout
    previous = read_sample(bench)
    before = warm_snapshot(bench["gateway_snapshot"](), bench["CONTEXT"], memory)
    idle_before = benchmark_idle(bench["BENCHMARK_LOCK"])
    streak = 0

    while deadline - time.monotonic() >= 2:
        time.sleep(2)
        current = read_sample(bench)
        status = warm_snapshot(bench["gateway_snapshot"](), bench["CONTEXT"], memory)
        idle = benchmark_idle(bench["BENCHMARK_LOCK"])
        cpu = bench["summarize_host"]([previous, current])["cpu_avg_pct"]
        pressure, gpu = current[3:]
        quiet = (
            status is not None and status == before and idle_before and idle
            and pressure == 1
            and cpu is not None and 0 <= cpu <= limits["host_preflight_cpu_limit_pct"]
            and gpu is not None and 0 <= gpu <= limits["host_preflight_gpu_limit_pct"]
        )
        streak = streak + 1 if quiet else 0
        print(json.dumps({"streak": streak, "cpu_pct": cpu, "gpu_pct": gpu, "memory_pressure": pressure,
                          "load1": current[1], "swap_mb": current[2], "gateway_warm": status is not None,
                          "benchmark_idle": idle}), flush=True)
        if streak == 3 and time.monotonic() <= deadline:
            return 0
        previous, before, idle_before = current, status, idle

    print("No quiet window before deadline.", file=sys.stderr)
    return 1


def remote_command(bench_source, limits, timeout, memory):
    payload = (
        "bench = {'__name__': 'bench', '__file__': 'bench.py'}\n"
        f"exec(compile({bench_source!r}, 'bench.py', 'exec'), bench)\n"
        "import ctypes, fcntl, json, os, sys, time\n"
        + "\n".join(inspect.getsource(function) for function in (
            benchmark_idle, warm_snapshot, read_sample, wait_for_window,
        ))
        + f"\nsys.exit(wait_for_window(bench, {limits!r}, {timeout!r}, {memory!r}))\n"
    )
    encoded = base64.b64encode(zlib.compress(payload.encode())).decode()
    command = "import base64,sys,zlib; exec(zlib.decompress(base64.b64decode(sys.argv[1])))"
    return shlex.join(["python3", "-c", command, encoded])


def main(argv=None):
    from run import HOST_PREFLIGHT_SETTINGS, IDENTIFIER

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tunnel", required=True)
    parser.add_argument("--memory", choices=("24G", "26G"), default="24G")
    parser.add_argument("--timeout", type=float, default=90)
    args = parser.parse_args(argv)
    if not IDENTIFIER.fullmatch(args.tunnel):
        parser.error("Invalid tunnel name.")
    if not 8 <= args.timeout <= 600:
        parser.error("--timeout must be between 8 and 600 seconds.")

    source = Path(__file__).with_name("bench.py").read_text(encoding="utf-8")
    command = remote_command(source, HOST_PREFLIGHT_SETTINGS, args.timeout, args.memory)
    try:
        return subprocess.run(
            ["vsterm", "run", args.tunnel, "--", command],
            stdin=subprocess.DEVNULL,
            timeout=args.timeout + 15,
        ).returncode
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"Remote quiet probe failed: {type(error).__name__}.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
