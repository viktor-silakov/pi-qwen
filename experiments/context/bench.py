#!/usr/bin/env python3
"""Run the Pi context benchmark on the Mac that hosts the Qwen LAN gateway."""

import argparse
from collections import Counter
from contextlib import contextmanager, nullcontext
import ctypes
from datetime import datetime, timezone
import fcntl
from functools import lru_cache
from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import resource
import selectors
import shutil
import signal
import socketserver
import stat
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from urllib.request import build_opener, ProxyHandler, Request
import uuid

CONTEXT = 1_048_576
ENDPOINT = "http://127.0.0.1:8787"
TOKEN_FILE = Path.home() / ".config/pi-qwen4/server-token"
BENCHMARK_LOCK = Path.home() / ".local/share/pi-qwen4/benchmark.lock"
GATEWAY_LOG = Path.home() / "Library/Logs/pi-qwen4/server.log"
MODEL = "qwen4:35b-a3b-nvfp4"
VARIANT = "local/qwen4"
SANDBOX = "/usr/bin/sandbox-exec"
TEST_TIMEOUT = 4
PI_TIMEOUT = 600
OUTPUT_LIMIT = 128 * 1024
BASH_TIMEOUT = 15
BASH_OUTPUT_LIMIT = 20 * 1024
BASH_COMMAND_LIMIT = 16 * 1024
AUTO_EXIT = 82
AUTO_REPLY_TIMEOUT = 75
ARTIFACT_LIMIT = 512 * 1024
HOST_SAMPLE_INTERVAL = 5
HOST_CPU_LOAD_INFO = 3
CPU_STATE_IDLE = 2
GPU_UTILIZATION = re.compile(rb'"Device Utilization %"\s*=\s*([0-9]+)')
GATEWAY_LOG_LIMIT = 1024 * 1024
GATEWAY_LOG_TAIL = 256
GATEWAY_STATUS_TIMEOUT = 1
GATEWAY_COMPLETION = re.compile(
    rb'^.*"POST /v1/chat/completions HTTP/[0-9.]+"[ \t]+200[ \t]+(?:-|[0-9]+|OK)[ \t\r]*$',
    re.MULTILINE,
)

GUARD = r"""
import { lstatSync, realpathSync, writeFileSync } from "node:fs";
import { relative, resolve, sep } from "node:path";
import { createConnection } from "node:net";
import { Type } from "typebox";

export default function (pi) {
  const cwd = realpathSync(process.cwd());
  const config = BENCHMARK_CONFIG;
  const readable = new Set(["main.py", ...config.files]);
  const writable = new Set(config.writable);

  if (config.socket) {
    pi.registerTool({
      name: "bash",
      label: "Bash",
      description: "Run Bash in the project directory with no network. Python 3 and standard shell utilities are available.",
      parameters: Type.Object({
        command: Type.String({ description: "Bash command to run in the project directory" }),
        timeout: Type.Optional(Type.Number({ description: "Timeout in seconds, up to 15" })),
      }),
      async execute(_id, params) {
        const outcome = await new Promise((accept, reject) => {
          const socket = createConnection(config.socket);
          let response = "";
          socket.setEncoding("utf-8");
          socket.on("connect", () => socket.write(JSON.stringify(params) + "\n"));
          socket.on("data", chunk => { response += chunk; });
          socket.on("end", () => {
            try { accept(JSON.parse(response)); } catch (error) { reject(error); }
          });
          socket.on("error", reject);
          socket.setTimeout(18000, () => socket.destroy(new Error("Bash broker timed out.")));
        });
        return {
          content: [{ type: "text", text: outcome.output + "\nExit code: " + outcome.code }],
          details: { benchmarkBash: true, exitCode: outcome.code, test: outcome.test, testPassed: outcome.testPassed },
          isError: outcome.code !== 0,
        };
      },
    });
  }

  pi.on("session_start", () => {
    if (pi.getThinkingLevel() !== config.effort) process.exit(80);
    if (config.state && !pi.getActiveTools().includes("step_state")) process.exit(78);
    if (config.socket) {
      if (!pi.getActiveTools().includes("bash")) process.exit(79);
      writeFileSync(config.ready, "ready", { flag: "wx" });
    }
  });
  pi.on("tool_call", event => {
    if (config.state && event.toolName === "step_state") return;
    if (config.socket && event.toolName === "bash") return;
    const path = event.input?.path;
    if (typeof path === "string" && !path.startsWith("~") && !path.startsWith("@")) {
      const rel = relative(cwd, resolve(cwd, path));
      if (rel && !rel.startsWith(".." + sep) && rel !== "..") {
        let checked = cwd;
        try {
          for (const part of rel.split(sep)) {
            checked = resolve(checked, part);
            const details = lstatSync(checked, { throwIfNoEntry: false });
            if (details?.isSymbolicLink() || (details?.isFile() && details.nlink !== 1)) {
              return { block: true, reason: "Symbolic links are outside the benchmark tool scope." };
            }
          }
        } catch {
          return { block: true, reason: "Could not verify the benchmark path." };
        }
        if (event.toolName === "read" && (config.socket || readable.has(rel))) return;
        if (["write", "edit"].includes(event.toolName) && writable.has(rel)) return;
      }
    }
    return { block: true, reason: "Use only the benchmark project and permitted submission files." };
  });
}
"""

AUTO_GUARD = r"""
import { existsSync, lstatSync, realpathSync, writeFileSync } from "node:fs";
import { relative, resolve, sep } from "node:path";
import { createConnection } from "node:net";
import { Type } from "typebox";

export default function (pi) {
  const cwd = realpathSync(process.cwd());
  const config = BENCHMARK_CONFIG;
  const readable = new Set(["main.py", ...config.files]);
  const writable = new Set(config.writable);

  function brokerRequest(payload, timeout) {
    return new Promise((accept, reject) => {
      const socket = createConnection(config.socket);
      let response = "";
      socket.setEncoding("utf-8");
      socket.on("connect", () => socket.write(JSON.stringify(payload) + "\n"));
      socket.on("data", chunk => { response += chunk; });
      socket.on("end", () => {
        try { accept(JSON.parse(response)); } catch (error) { reject(error); }
      });
      socket.on("error", reject);
      socket.setTimeout(timeout, () => socket.destroy(new Error("Broker timed out.")));
    });
  }

  if (config.auto) {
    let edited = false;
    let candidate = false;
    let sequence = 0;
    pi.on("before_agent_start", () => { candidate = false; });
    pi.on("tool_result", event => {
      if (event.toolName === "write" || event.toolName === "edit") {
        const path = event.input?.path;
        if (typeof path === "string" && resolve(cwd, path) === resolve(cwd, "main.py")) {
          if (!event.isError) edited = true;
          candidate = false;
        }
      }
      if (event.toolName === "bash") {
        candidate = edited && !event.isError && event.details?.benchmarkBash === true && event.details.exitCode === 0;
      }
    });
    function emitAuto(type, id) {
      return new Promise((done, fail) => {
        const message = JSON.stringify({ type, id, nonce: config.auto.nonce }) + "\n";
        process.stderr.write(message, error => error ? fail(error) : done());
      });
    }
    // The next provider request cannot begin until this boundary settles.
    pi.on("context", async () => {
      if (!candidate || !existsSync(config.auto.ready)) return;
      candidate = false;
      const id = ++sequence;
      try {
        await emitAuto("benchmark_auto_request", id);
        const response = await brokerRequest({ verify: id, nonce: config.auto.nonce }, config.auto.timeout);
        if (response.accepted !== true) return;
        await emitAuto("benchmark_auto_accepted", id);
        process.exit(config.auto.exit);
      } catch {
        // Missing verifier or closed socket lets the normal run continue.
      }
    });
  }

  if (config.socket) {
    pi.registerTool({
      name: "bash",
      label: "Bash",
      description: "Run Bash in the project directory with no network. Python 3 and standard shell utilities are available.",
      parameters: Type.Object({
        command: Type.String({ description: "Bash command to run in the project directory" }),
        timeout: Type.Optional(Type.Number({ description: "Timeout in seconds, up to 15" })),
      }),
      async execute(_id, params) {
        const outcome = await brokerRequest({ command: params.command, timeout: params.timeout }, 18000);
        return {
          content: [{ type: "text", text: outcome.output + "\nExit code: " + outcome.code }],
          details: { benchmarkBash: true, exitCode: outcome.code, test: outcome.test, testPassed: outcome.testPassed },
          isError: outcome.code !== 0,
        };
      },
    });
  }

  pi.on("session_start", () => {
    if (pi.getThinkingLevel() !== config.effort) process.exit(80);
    if (config.state && !pi.getActiveTools().includes("step_state")) process.exit(78);
    if (config.socket) {
      if (!pi.getActiveTools().includes("bash")) process.exit(79);
      writeFileSync(config.ready, "ready", { flag: "wx" });
    }
  });
  pi.on("tool_call", event => {
    if (config.state && event.toolName === "step_state") return;
    if (config.socket && event.toolName === "bash") return;
    const path = event.input?.path;
    if (typeof path === "string" && !path.startsWith("~") && !path.startsWith("@")) {
      const rel = relative(cwd, resolve(cwd, path));
      if (rel && !rel.startsWith(".." + sep) && rel !== "..") {
        let checked = cwd;
        try {
          for (const part of rel.split(sep)) {
            checked = resolve(checked, part);
            const details = lstatSync(checked, { throwIfNoEntry: false });
            if (details?.isSymbolicLink() || (details?.isFile() && details.nlink !== 1)) {
              return { block: true, reason: "Symbolic links are outside the benchmark tool scope." };
            }
          }
        } catch {
          return { block: true, reason: "Could not verify the benchmark path." };
        }
        if (event.toolName === "read" && (config.socket || readable.has(rel))) return;
        if (["write", "edit"].includes(event.toolName) && writable.has(rel)) return;
      }
    }
    return { block: true, reason: "Use only the benchmark project and permitted submission files." };
  });
}
"""

WORKING_CONTEXT_HOOK = r"""
  const projection = { projection_calls: 0, projection_changes: 0 };
  pi.on("context", event => {
    try {
      const next = projectWorking(event.messages);
      if (!Array.isArray(next)) process.exit(81);
      projection.projection_calls++;
      if (next !== event.messages) projection.projection_changes++;
      writeFileSync(COUNTER_FILE, JSON.stringify(projection));
      if (next !== event.messages) return { messages: next };
    } catch {
      process.exit(81);
    }
  });
"""

METRIC_KEYS = (
    "input", "output", "cache_read", "cache_write", "total_tokens", "turns",
    "tool_calls", "tool_errors", "refusals", "errors", "timeouts", "program_timeouts",
    "bash_successes", "bash_test_runs", "bash_test_successes", "max_input_tokens",
)


class BenchmarkError(Exception):
    """Errors safe to report without gateway responses and generated code."""


@contextmanager
def benchmark_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BenchmarkError("Another benchmark is running on this host.") from None
        yield
    finally:
        os.close(descriptor)


class SwapUsage(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_uint64),
        ("available", ctypes.c_uint64),
        ("used", ctypes.c_uint64),
        ("page_size", ctypes.c_uint32),
        ("encrypted", ctypes.c_int),
    ]


@lru_cache(maxsize=1)
def mach_host_functions():
    lib = ctypes.CDLL(None)
    lib.mach_host_self.argtypes = ()
    lib.mach_host_self.restype = ctypes.c_uint
    lib.host_statistics.argtypes = (
        ctypes.c_uint, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint),
    )
    lib.host_statistics.restype = ctypes.c_int
    lib.sysctlbyname.argtypes = (
        ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t,
    )
    lib.sysctlbyname.restype = ctypes.c_int
    # Keep one Mach port reference for the lifetime of the benchmark process.
    return lib, lib.mach_host_self()


def gpu_utilization():
    try:
        result = subprocess.run(
            ["/usr/sbin/ioreg", "-r", "-c", "AGXAccelerator", "-d", "1"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=0.5, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = GPU_UTILIZATION.search(result.stdout)
    if match:
        value = int(match[1])
        if 0 <= value <= 100:
            return value
    return None


def read_host_sample():
    if sys.platform != "darwin":
        return None, None, None, None, None
    try:
        load1 = os.getloadavg()[0]
    except OSError:
        load1 = None
    try:
        lib, host = mach_host_functions()
    except (AttributeError, OSError):
        return None, load1, None, None, gpu_utilization()

    ticks = (ctypes.c_uint32 * 4)()
    count = ctypes.c_uint(len(ticks))
    cpu = None
    if lib.host_statistics(host, HOST_CPU_LOAD_INFO, ticks, ctypes.byref(count)) == 0 and count.value == len(ticks):
        cpu = tuple(ticks)

    swap = SwapUsage()
    size = ctypes.c_size_t(ctypes.sizeof(swap))
    swap_mb = None
    if lib.sysctlbyname(b"vm.swapusage", ctypes.byref(swap), ctypes.byref(size), None, 0) == 0:
        swap_mb = swap.used / (1024 ** 2)

    pressure = ctypes.c_uint32()
    size = ctypes.c_size_t(ctypes.sizeof(pressure))
    pressure_level = None
    if lib.sysctlbyname(b"kern.memorystatus_vm_pressure_level", ctypes.byref(pressure), ctypes.byref(size), None, 0) == 0:
        # The macOS dispatch levels are 1 (normal), 2 (warning), 4 (critical).
        if pressure.value in (1, 2, 4):
            pressure_level = pressure.value
    return cpu, load1, swap_mb, pressure_level, gpu_utilization()


def summarize_host(samples):
    cpu_ticks, load1, swap, pressure, gpu = zip(*samples) if samples else ((), (), (), (), ())
    cpu_intervals = []
    previous = None
    for current in cpu_ticks:
        if current is None:
            continue
        if previous is not None:
            delta = [(after - before) % (2 ** 32) for before, after in zip(previous, current)]
            total = sum(delta)
            if total:
                cpu_intervals.append((total - delta[CPU_STATE_IDLE], total))
        previous = current

    def peak(values):
        return max((value for value in values if value is not None), default=None)

    def rounded(value):
        return round(value, 2) if value is not None else None

    swap_peak = peak(swap)
    gpu_levels = [value for value in gpu if value is not None]
    busy_cpu = sum(busy for busy, _ in cpu_intervals)
    total_cpu = sum(total for _, total in cpu_intervals)
    return {
        "samples": sum(any(value is not None for value in sample) for sample in samples),
        "cpu_avg_pct": rounded(100 * busy_cpu / total_cpu) if total_cpu else None,
        "cpu_peak_pct": rounded(peak(100 * busy / total for busy, total in cpu_intervals)),
        "gpu_avg_pct": rounded(sum(gpu_levels) / len(gpu_levels)) if gpu_levels else None,
        "gpu_peak_pct": peak(gpu_levels),
        "load1_peak": rounded(peak(load1)),
        "swap_peak_mb": rounded(swap_peak),
        "swap_growth_mb": rounded(swap_peak - swap[0]) if swap and swap[0] is not None else None,
        "memory_pressure_peak": peak(pressure),
    }


@contextmanager
def sample_host(interval=HOST_SAMPLE_INTERVAL):
    samples = []
    stopped = threading.Event()

    def capture():
        try:
            samples.append(read_host_sample())
        except (OSError, ctypes.ArgumentError):
            samples.append((None, None, None, None, None))

    def poll():
        while not stopped.wait(interval):
            capture()

    capture()
    worker = threading.Thread(target=poll, daemon=True)
    try:
        worker.start()
    except RuntimeError:
        worker = None
    try:
        yield samples
    finally:
        stopped.set()
        if worker is not None:
            worker.join()
        capture()


def gateway_log_position(path):
    try:
        with path.open("rb") as stream:
            metadata = os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                return None
            tail_size = min(metadata.st_size, GATEWAY_LOG_TAIL)
            stream.seek(metadata.st_size - tail_size)
            tail = stream.read(tail_size)
            if len(tail) == tail_size:
                return metadata.st_dev, metadata.st_ino, metadata.st_size, sha256(tail).digest()
    except OSError:
        pass
    return None


def gateway_completions(path, initial, final, turns):
    if initial is None or final is None or initial[:2] != final[:2]:
        return None
    start, end = initial[2], final[2]
    if not 0 <= end - start <= GATEWAY_LOG_LIMIT:
        return None
    try:
        with path.open("rb") as stream:
            current = os.fstat(stream.fileno())
            if (current.st_dev, current.st_ino) != final[:2] or current.st_size < end:
                return None
            for position, fingerprint in (initial[2:], final[2:]):
                tail_size = min(position, GATEWAY_LOG_TAIL)
                stream.seek(position - tail_size)
                if sha256(stream.read(tail_size)).digest() != fingerprint:
                    return None
            stream.seek(start)
            delta = stream.read(end - start)
    except OSError:
        return None
    if len(delta) != end - start:
        return None
    matches = sum(1 for _ in GATEWAY_COMPLETION.finditer(delta))
    return matches if matches or not turns else None


def request(path, *, timeout=10):
    token = TOKEN_FILE.read_text().strip()
    opener = build_opener(ProxyHandler({}))
    with opener.open(Request(ENDPOINT + path, headers={"Authorization": "Bearer " + token}), timeout=timeout) as response:
        return json.load(response)


def gateway_snapshot():
    try:
        status = request("/status", timeout=GATEWAY_STATUS_TIMEOUT)
    except (OSError, ValueError, HTTPException):
        return {}
    if not isinstance(status, dict):
        return {}
    snapshot = {
        key: status[key] for key in ("active", "ready", "paused")
        if type(status.get(key)) is bool
    }
    memory = status.get("memory")
    if isinstance(memory, str) and memory.strip():
        snapshot["memory"] = memory.strip().upper()
    for key, minimum in (("context", 1), ("generation", 0)):
        value = status.get(key)
        if type(value) is int and value >= minimum:
            snapshot[key] = value
    return snapshot


def gateway_window_metrics(before, after):
    config = ("context", "memory", "generation")
    required = {"active", "ready", "paused", *config}
    cold = before.get("paused") is True or before.get("ready") is False
    changed = any(key in before and key in after and before[key] != after[key] for key in config)
    return {
        "gateway_overlap": int(before.get("active") is True),
        "gateway_restart": int(cold or changed),
        "gateway_unverified": int(not required.issubset(before) or not required.issubset(after)),
    }


def verify_server():
    status = request("/status")
    if status["context"] != CONTEXT:
        raise BenchmarkError("Gateway context is not 1048576.")
    if VARIANT not in [model["id"] for model in request("/v1/models")["data"]]:
        raise BenchmarkError("Gateway does not advertise the expected model variant.")
    return status


def client_env(temp):
    # The launcher reads the token from its existing token file.
    return {
        "HOME": str(Path.home()),
        "PATH": os.environ.get("PATH", os.defpath),
        "TMPDIR": str(temp),
        "LANG": "en_US.UTF-8",
        "PI_QWEN4_PACKAGES": "0",
        "PI_CODING_AGENT_DIR": str(temp / "unused-shared-profile"),
        "NODE_DISABLE_COMPILE_CACHE": "1",
    }


def run_process(command, cwd, env, timeout, **options):
    with subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True, **options) as child:
        try:
            stdout, stderr = child.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            child.communicate()
            raise
        return subprocess.CompletedProcess(command, child.returncode, stdout, stderr)


def matcher(operation, kind, paths):
    return f'({operation} ' + " ".join(f'({kind} {json.dumps(str(path))})' for path in paths) + ")"


def test_limits():
    resource.setrlimit(resource.RLIMIT_CPU, (2, 3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (OUTPUT_LIMIT, OUTPUT_LIMIT))
    resource.setrlimit(resource.RLIMIT_NOFILE, (48, 48))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def fixture_parents(work, files):
    return sorted({parent for file in files for parent in file.parents if work in parent.parents})


def inspect_program(work, script, argv, stdin, files=()):
    executable = Path(sys.executable).resolve()
    stdlib = Path(sysconfig.get_path("stdlib")).resolve()
    framework = Path(sys.base_prefix).resolve()
    executable_app = framework / "Resources/Python.app/Contents/MacOS/Python"
    trusted_executables = [executable, executable_app]
    rules = "\n".join((
        "(version 1)", "(allow default)", "(deny network*)", "(deny process-fork)",
        "(deny process-exec)", matcher("allow process-exec", "literal", trusted_executables),
        "(deny file-write*)", "(deny file-read-data)",
        matcher("deny file-read-metadata", "subpath", [work.parent / "runtime" / "auto-control"]),
        matcher("allow file-read-data", "literal", [
            "/", "/dev/null", "/dev/random", "/dev/urandom", work, executable, script, *files,
            framework / "Python", framework / "Python3", *fixture_parents(work, files),
        ]),
        matcher("allow file-read-data", "subpath", ["/System", "/usr/lib", stdlib, framework / "bin", framework / "Resources"]),
        matcher("deny file-read-data", "subpath", [
            Path(sysconfig.get_path("purelib")).resolve(), stdlib / "site-packages",
        ]),
    ))
    command = [SANDBOX, "-p", rules, str(executable), "-ISB", str(script), *argv]
    return bounded_process(command, work, {}, stdin, TEST_TIMEOUT, OUTPUT_LIMIT, test_limits)


def stop_group(child):
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    child.wait()


def bounded_process(command, work, env, stdin, timeout, output_limit, limits):
    with subprocess.Popen(
        command, cwd=work, env=env, start_new_session=True, preexec_fn=limits,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as child, selectors.DefaultSelector() as selector:
        pending = memoryview(stdin.encode())
        output = {child.stdout: bytearray(), child.stderr: bytearray()}
        for stream in output:
            selector.register(stream, selectors.EVENT_READ)
        if pending:
            os.set_blocking(child.stdin.fileno(), False)
            selector.register(child.stdin, selectors.EVENT_WRITE)
        else:
            child.stdin.close()
        deadline = time.monotonic() + timeout
        try:
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                for key, interests in selector.select(remaining):
                    stream = key.fileobj
                    if interests == selectors.EVENT_WRITE:
                        try:
                            pending = pending[os.write(key.fd, pending):]
                        except BrokenPipeError:
                            pending = pending[len(pending):]
                        if not pending:
                            selector.unregister(stream)
                            stream.close()
                        continue
                    data = os.read(key.fd, 16384)
                    if not data:
                        selector.unregister(stream)
                        continue
                    buffer = output[stream]
                    buffer.extend(data)
                    if len(buffer) > output_limit:
                        return subprocess.CompletedProcess(command, 125, "", "Program exceeded output limit.")
            child.wait(timeout=max(0, deadline - time.monotonic()))
        finally:
            stop_group(child)
        return subprocess.CompletedProcess(
            command, child.returncode, output[child.stdout].decode(errors="replace"),
            output[child.stderr].decode(errors="replace"),
        )


def verify_sandbox(temp):
    work = temp / "sandbox-check"
    work.mkdir()
    outside = temp / "outside.txt"
    outside.write_text("outside\n")
    script = work / "main.py"
    script.write_text(
        "import json, os, socket, sys\n"
        "checks = [lambda: open(sys.argv[1]).read(), lambda: open('new-file', 'w'), "
        "lambda: socket.create_connection(('127.0.0.1', 8787), 1), os.fork, lambda: os.execv('/bin/echo', ['echo'])]\n"
        "for check in checks:\n"
        "    try:\n"
        "        check()\n"
        "    except PermissionError:\n"
        "        continue\n"
        "    raise SystemExit(1)\n"
        "print('isolated')\n"
    )
    proof = inspect_program(work, script, [str(outside)], "")
    if proof.returncode != 0 or proof.stdout.strip() != "isolated" or (work / "new-file").exists():
        raise BenchmarkError(f"Generated-program sandbox self-test failed ({proof.returncode}).")


SYSTEM_COMMANDS = (
    "/bin/bash", "/bin/cat", "/bin/chmod", "/bin/cp", "/bin/echo", "/bin/ls",
    "/bin/mkdir", "/bin/mv", "/bin/pwd", "/bin/rm", "/bin/sh", "/bin/sleep",
    "/usr/bin/awk", "/usr/bin/basename", "/usr/bin/cmp", "/usr/bin/cut",
    "/usr/bin/diff", "/usr/bin/dirname", "/usr/bin/env", "/usr/bin/find",
    "/usr/bin/grep", "/usr/bin/head", "/usr/bin/mktemp", "/usr/bin/paste",
    "/usr/bin/printf", "/usr/bin/sed", "/usr/bin/sort", "/usr/bin/stat",
    "/usr/bin/tail", "/usr/bin/tee", "/usr/bin/touch", "/usr/bin/tr",
    "/usr/bin/uniq", "/usr/bin/wc", "/usr/bin/xargs",
)


def bash_limits(max_processes):
    resource.setrlimit(resource.RLIMIT_CPU, (5, 6))
    resource.setrlimit(resource.RLIMIT_FSIZE, (2 * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NPROC, (max_processes, max_processes))


UNITTEST_COMMAND = re.compile(
    r"(?:^|[;&|()\n])\s*(?:[A-Za-z_]\w*=[^\s;&|]+\s+)*(?:[^\s;&|]+/)?"
    r"python(?:3(?:\.[0-9]+)?)?\s+(?:-[A-Za-z]+\s+)*(?:-m\s+unittest\b|(?:\./)?test_acceptance\.py\b)"
)
UNITTEST_SUMMARY = re.compile(r"^Ran [1-9][0-9]* tests? in [0-9.]+s\s*$", re.MULTILINE)
UNITTEST_OUTCOME = re.compile(r"^(OK|FAILED)(?: \(.*\))?\s*$", re.MULTILINE)


def test_evidence(command, output):
    if not UNITTEST_COMMAND.search(command):
        return None
    summaries = list(UNITTEST_SUMMARY.finditer(output))
    if not summaries:
        return None
    status = UNITTEST_OUTCOME.search(output, summaries[-1].end())
    return status is not None and status.group(1) == "OK"


def bash_policy(work, binaries, immutable):
    executable = Path(sys.executable).resolve()
    framework = Path(sys.base_prefix).resolve()
    stdlib = Path(sysconfig.get_path("stdlib")).resolve()
    python_app = framework / "Resources/Python.app/Contents/MacOS/Python"
    commands = [*SYSTEM_COMMANDS, executable, python_app]
    fixture_directories = {
        parent for file in immutable for parent in file.parents
        if parent != work and work in parent.parents
    }
    rules = [
        "(version 1)", "(deny default)",
        "(allow file-read-metadata)", "(allow process-fork)",
        matcher("deny file-read-metadata", "subpath", [binaries.parent / "auto-control"]),
        "(allow sysctl-read (sysctl-name \"kern.osrelease\") (sysctl-name \"hw.ncpu\"))",
        matcher("allow process-exec", "literal", commands),
        matcher("allow file-read-data", "literal", [
            "/", "/dev/null", "/dev/random", "/dev/urandom", *commands,
            framework / "Python", framework / "Python3",
        ]),
        matcher("allow file-read-data", "subpath", [
            work, binaries, "/System/Library", "/usr/lib", stdlib, framework / "Resources",
        ]),
        matcher("deny file-read-data", "subpath", [
            Path(sysconfig.get_path("purelib")).resolve(), stdlib / "site-packages",
        ]),
        matcher("allow file-write*", "subpath", [work]),
    ]
    if immutable:
        rules.append(matcher("deny file-write*", "literal", sorted(set(immutable) | fixture_directories)))
    return "\n".join(rules)


def bash_response(command, timeout, work, binaries, rules, process_limit):
    env = {
        "PATH": f"{binaries}:/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work),
        "LANG": "C", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "PYTHONUTF8": "1",
    }
    try:
        process = bounded_process(
            [SANDBOX, "-p", rules, "/bin/bash", "--noprofile", "--norc", "-c", command],
            work, env, "", timeout, BASH_OUTPUT_LIMIT, lambda: bash_limits(process_limit),
        )
    except subprocess.TimeoutExpired:
        return {"code": 124, "output": "Bash command timed out.", "test": False}
    except (OSError, subprocess.SubprocessError):
        return {"code": 126, "output": "Could not start the Bash sandbox.", "test": False}
    output = (process.stdout + process.stderr)[:BASH_OUTPUT_LIMIT]
    evidence = test_evidence(command, process.stderr + "\n" + process.stdout)
    return {"code": process.returncode, "output": output, "test": evidence is not None, "testPassed": evidence}


def auto_reply_path(runtime, request_id):
    return runtime / "auto-control" / f"auto-{request_id}.json"


def broker_verdict(runtime, request, spec):
    request_id = request.get("verify")
    nonce = spec.get("auto_nonce")
    if not nonce or request.get("nonce") != nonce or type(request_id) is not int or request_id < 1:
        return {"accepted": False}
    reply = auto_reply_path(runtime, request_id)
    deadline = time.monotonic() + AUTO_REPLY_TIMEOUT - 2
    while time.monotonic() < deadline:
        try:
            return {"accepted": json.loads(reply.read_text(encoding="utf-8")) is True}
        except FileNotFoundError:
            time.sleep(0.025)
        except (OSError, ValueError):
            break
    return {"accepted": False}


def bash_broker(runtime):
    spec = json.loads((runtime / "bash-spec.json").read_text())
    work = Path(spec["work"])
    binaries = runtime / "bin"
    binaries.mkdir()
    for name in ("python", "python3"):
        (binaries / name).symlink_to(Path(sys.executable).resolve())
    rules = bash_policy(work, binaries, [work / name for name in spec["immutable"]])
    processes = subprocess.check_output(["/bin/ps", "-U", str(os.getuid()), "-o", "pid="], text=True)
    process_limit = max(64, len(processes.splitlines()) + 24)

    class RequestHandler(socketserver.StreamRequestHandler):
        def handle(self):
            self.request.settimeout(2)
            try:
                request = json.loads(self.rfile.readline(BASH_COMMAND_LIMIT + 1))
                if not isinstance(request, dict):
                    raise ValueError
                if "verify" in request:
                    response = broker_verdict(runtime, request, spec)
                else:
                    command = request["command"]
                    timeout = float(request.get("timeout", BASH_TIMEOUT))
                    if not isinstance(command, str) or not command or len(command.encode()) > BASH_COMMAND_LIMIT or "\0" in command:
                        raise ValueError
                    response = bash_response(command, min(BASH_TIMEOUT, max(1, timeout)),
                                             work, binaries, rules, process_limit)
            except (OSError, ValueError, TypeError, KeyError):
                response = {"code": 126, "output": "Invalid Bash request.", "test": False}
            try:
                self.wfile.write(json.dumps(response).encode())
            except OSError:
                pass

    def stop(_signum, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    old_mask = os.umask(0o077)
    try:
        with socketserver.UnixStreamServer(str(runtime / "bash.sock"), RequestHandler) as server:
            server.serve_forever()
    finally:
        os.umask(old_mask)


@contextmanager
def development_shell(runtime, work, immutable, auto_nonce=None):
    (runtime / "bash-spec.json").write_text(json.dumps({
        "work": str(work), "immutable": list(immutable), "auto_nonce": auto_nonce,
    }))
    pathname = runtime / "bash.sock"
    arguments = [sys.executable, "-ISB", str(Path(__file__).resolve()), "--bash-broker", str(runtime)]
    with subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, env={}) as worker:
        try:
            deadline = time.monotonic() + 5
            while not pathname.exists():
                if worker.poll() is not None or time.monotonic() >= deadline:
                    raise BenchmarkError("Could not start the Bash broker.")
                time.sleep(0.02)
            yield pathname
        finally:
            worker.terminate()
            try:
                worker.wait(timeout=3)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()


def pi_command(launcher, guard, prompt, has_fixtures, extension, guidance=None, development=False, effort="low"):
    active_tools = ["read", "write"] if has_fixtures else ["write"]
    if development:
        active_tools = ["read", "edit", "write", "bash"]
    if extension:
        active_tools.append("step_state")
    command = [
        launcher, "--client", "pi", "--server", ENDPOINT, "--token-file", str(TOKEN_FILE),
        "--no-vsterm", "--no-system-agents", "--context", "1m", "--effort", effort,
        "--max-tokens", "16k", "--",
        "--mode", "rpc" if development else "json", "--no-session", "--no-context-files", "--no-skills",
        "--no-extensions", "--no-prompt-templates", "--no-themes", "--no-approve",
        "--tools", ",".join(active_tools), "-e", str(guard),
    ]
    for path in (extension, guidance):
        if path:
            command.extend(["-e", str(path)])
    if not development:
        command.extend(["-p", prompt])
    return command


def development_launcher(command, runtime):
    # The installed shim uses /bin/sh, which macOS implements through /bin/bash.
    # Invoke the same pinned Python entrypoint directly so the Pi process cannot
    # execute Bash even if the benchmark extension fails before startup.
    env = client_env(runtime)
    root = Path.home() / ".local/share/pi-qwen4"
    entrypoint = root / "remote/current/pi-qwen4-remote"
    profile = root / "remote/state"
    if entrypoint.is_file() and (profile / "lifecycle.lock").is_file():
        env["PI_QWEN4_REMOTE_STATE"] = str(profile)
        env["PI_QWEN4_PI"] = str(root / "pi/bin/pi")
        return [sys.executable, str(entrypoint), *command[1:]], env
    return [sys.executable, command[0], *command[1:]], env


def pi_permissions(launcher, runtime, writable, development=False):
    # The installed wrapper briefly opens its existing lifecycle lock in append mode.
    state_dirs = [Path.home() / ".local/share/pi-qwen4/remote/state",
                  Path(launcher).resolve().parent / ".state/qwen4"]
    locks = [state / "lifecycle.lock" for state in state_dirs if (state / "lifecycle.lock").is_file()]
    transient_locks = [state / "pi" / name for state in state_dirs for name in (
        "settings.json.lock", "auth.json.lock", "models-store.json.lock",
    )]
    if not locks:
        raise BenchmarkError("The remote wrapper must already be initialized.")
    rules = [
        "(version 1)", "(allow default)", "(deny file-write*)",
        matcher("allow file-write*", "literal", [*writable, *locks]),
        matcher("allow file-write*", "subpath", [runtime, *transient_locks]),
    ]
    if development:
        # RPC waits for the guard before receiving any model prompt. The native Bash
        # executable is also unavailable to the client at the OS boundary.
        node = shutil.which("node")
        if not node:
            raise BenchmarkError("The Pi launcher cannot find Node.")
        python = Path(sys.executable).resolve()
        framework = Path(sys.base_prefix).resolve()
        executables = [Path(launcher).resolve(), Path(node).resolve(), python, "/usr/bin/env",
                       framework / "Resources/Python.app/Contents/MacOS/Python",
                       (Path.home() / ".local/share/pi-qwen4/pi/bin/pi").resolve()]
        rules.extend(("(deny process-exec)", matcher("allow process-exec", "literal", executables)))
    return [SANDBOX, "-p", "\n".join(rules)]


class ContextMetrics:
    """Summarize context input and completed text results without retaining payloads."""

    def __init__(self, work):
        self.work = work
        self.input_by_turn = []
        self.read_paths = {}
        self.last_reads = {}
        self.seen_outputs = set()
        self.repeated_reads = 0
        self.unchanged_reads = 0
        self.tool_output_bytes = 0
        self.duplicate_tool_output_bytes = 0

    def note_tool_event(self, event):
        kind = event.get("type")
        name = event.get("toolName")
        call_id = event.get("toolCallId")
        if kind == "tool_execution_start" and name == "read":
            args = event.get("args")
            path = args.get("path") if isinstance(args, dict) else None
            if isinstance(call_id, str) and isinstance(path, str) and path:
                self.read_paths[call_id] = os.path.normpath(os.path.join(self.work, path))
        if kind != "tool_execution_end":
            return

        path = self.read_paths.pop(call_id, None) if isinstance(call_id, str) else None
        result = event.get("result")
        content = result.get("content") if isinstance(result, dict) else None
        if not isinstance(content, list):
            return
        digest = sha256()
        size = 0
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "text":
                continue
            text = block.get("text")
            if isinstance(text, str) and text:
                payload = text.encode("utf-8", errors="replace")
                digest.update(len(payload).to_bytes(8, "big"))
                digest.update(payload)
                size += len(payload)
        fingerprint = digest.digest()
        self.tool_output_bytes += size
        if size:
            if fingerprint in self.seen_outputs:
                self.duplicate_tool_output_bytes += size
            self.seen_outputs.add(fingerprint)
        if path is not None and name == "read" and not event.get("isError"):
            if path in self.last_reads:
                self.repeated_reads += 1
                self.unchanged_reads += int(self.last_reads[path] == fingerprint)
            self.last_reads[path] = fingerprint

    def summarize(self):
        inputs = self.input_by_turn
        return {
            "input_by_turn": inputs,
            "peak_input_tokens": max(inputs, default=0),
            # These are input-size proxies. They cannot establish prefix identity.
            "context_growth_tokens": sum(max(0, current - previous) for previous, current in zip(inputs, inputs[1:])),
            "replay_input_tokens": sum(min(previous, current) for previous, current in zip(inputs, inputs[1:])),
            "tool_output_bytes": self.tool_output_bytes,
            "duplicate_tool_output_bytes": self.duplicate_tool_output_bytes,
            "repeated_reads": self.repeated_reads,
            "unchanged_reads": self.unchanged_reads,
        }


def read_metrics(lines, stages=None, context_metrics=None):
    metrics = dict.fromkeys(METRIC_KEYS, 0)
    tools = Counter()
    provider_verified = False
    active_stage = None
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if context_metrics is not None and kind in ("tool_execution_start", "tool_execution_end"):
            context_metrics.note_tool_event(event)
        message = event.get("message", {})
        if kind == "message_end" and message.get("role") == "assistant":
            metrics["turns"] += 1
            if message.get("provider") != "qwen4-lan" or message.get("model") != MODEL:
                raise BenchmarkError("Pi reported an unexpected assistant provider or model.")
            provider_verified = True
            usage = message.get("usage") or {}
            current_input = sum(usage.get(key, 0) for key in ("input", "cacheRead", "cacheWrite"))
            if context_metrics is not None:
                context_metrics.input_by_turn.append(current_input)
            metrics["max_input_tokens"] = max(metrics["max_input_tokens"], current_input)
            for key, source in (
                ("input", "input"), ("output", "output"), ("total_tokens", "totalTokens"),
                ("cache_read", "cacheRead"), ("cache_write", "cacheWrite"),
            ):
                metrics[key] += usage.get(source, 0)
            metrics["errors"] += int(message.get("stopReason") in ("error", "aborted"))
            assistant_text = " ".join(
                block.get("text", "") for block in message.get("content", ()) if block.get("type") == "text"
            )
            if message.get("stopReason") == "stop" and re.match(
                r"^\s*(?:sorry[, ]+)?i (?:cannot|can't|won't|am unable to)\b", assistant_text, re.IGNORECASE
            ):
                metrics["refusals"] += 1
        elif kind == "tool_execution_end":
            name = event.get("toolName")
            tools[name if name in ("read", "write", "edit", "bash", "step_state") else "other"] += 1
            metrics["tool_calls"] += 1
            metrics["tool_errors"] += int(bool(event.get("isError")))
        elif kind == "benchmark_stage" and stages is not None:
            active_stage = {"name": event["name"], "passed": None}
            stages.append(active_stage)
        if kind == "tool_execution_end" and event.get("toolName") == "bash":
            details = (event.get("result") or {}).get("details") or {}
            if details.get("benchmarkBash"):
                passed = details.get("exitCode") == 0
                metrics["bash_successes"] += int(passed)
                metrics["tool_errors"] += int(not passed and not event.get("isError"))
                if details.get("test"):
                    test_passed = details.get("testPassed", passed)
                    metrics["bash_test_runs"] += 1
                    metrics["bash_test_successes"] += int(test_passed is True)
                    if active_stage is not None:
                        active_stage["passed"] = test_passed
    return metrics, dict(tools), provider_verified


class AutoAccepted(Exception):
    """Authenticated completion at the final RPC context boundary."""


def browser_accepted(stdout: str) -> bool:
    from bridge import request_check

    return request_check(stdout, Path(__file__).resolve().parent)


def submission_source(script):
    with os.fdopen(os.open(script, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1 or metadata.st_size > OUTPUT_LIMIT:
            raise ValueError("Invalid submission file.")
        source = stream.read(OUTPUT_LIMIT + 1)
        if len(source) > OUTPUT_LIMIT:
            raise ValueError("Invalid submission size.")
        current = script.lstat()
        if (current.st_ino, current.st_dev) != (metadata.st_ino, metadata.st_dev) or current.st_nlink != 1:
            raise ValueError("Submission changed during read.")
        return source


def original_fixtures(work, fixtures, immutable):
    for name in immutable:
        fixture = work / name
        if fixture.is_symlink() or not fixture.is_file() or fixture.read_bytes() != fixtures[name].encode():
            raise BenchmarkError("An immutable benchmark fixture changed.")


def check_submission(task, work, script, immutable, source, captured, metrics, *, browser=False):
    def run(argv, stdin):
        try:
            completed = inspect_program(work, script, argv, stdin, [work / name for name in immutable])
            if browser and completed.returncode == 0:
                captured.append(completed.stdout)
            return completed
        except subprocess.TimeoutExpired:
            metrics["program_timeouts"] += 1
            return subprocess.CompletedProcess(argv, 124, "", "Program timed out.")

    checks = task["check"](run)
    check_source = task.get("check_source")
    if check_source and source is not None:
        checks = [*checks, *check_source(source.decode("utf-8"))]
    return checks


def checks_passed(checks):
    return bool(checks) and all(check.get("passed") is True for check in checks)


class AutoCheck:
    def __init__(self, runtime, task_id, task, work, script, fixtures, immutable):
        self.runtime = runtime
        self.nonce = uuid.uuid4().hex
        self.ready = runtime / "auto-control" / "ready"
        self.ready.parent.mkdir(mode=0o700)
        self.task_id = task_id
        self.task = task
        self.work = work
        self.script = script
        self.fixtures = fixtures
        self.immutable = immutable
        self.checked = 0
        self.stopped = 0
        self.accepted_source = None
        self.accepted_stdout = None
        self.seen = set()
        if script.is_file():
            self.seen.add(sha256(submission_source(script)).digest())

    def config(self):
        return {"nonce": self.nonce, "ready": str(self.ready),
                "timeout": AUTO_REPLY_TIMEOUT * 1000, "exit": AUTO_EXIT}

    def verify(self):
        try:
            source = submission_source(self.script)
            fingerprint = sha256(source).digest()
            if fingerprint in self.seen:
                return False
            self.seen.add(fingerprint)
            self.checked += 1
            original_fixtures(self.work, self.fixtures, self.immutable)
            captured = []
            browser = self.task_id == "browser-report"
            checks = check_submission(self.task, self.work, self.script, self.immutable,
                                      source, captured, {"program_timeouts": 0}, browser=browser)
            if not checks_passed(checks) or (browser and (
                len(captured) != 1 or browser_accepted(captured[0]) is not True
            )):
                return False
            original_fixtures(self.work, self.fixtures, self.immutable)
            if submission_source(self.script) != source:
                return False
            self.accepted_source = source
            if browser:
                self.accepted_stdout = captured[0]
            return True
        except Exception:
            # The control path is optional and emits no hidden diagnostics.
            return False

    def reply(self, request_id, accepted):
        reply = auto_reply_path(self.runtime, request_id)
        temporary = reply.with_suffix(".tmp")
        temporary.write_text(json.dumps(accepted), encoding="utf-8")
        temporary.replace(reply)


def send_rpc_prompt(stdin, request, deadline, command, timeout):
    data = memoryview(json.dumps(request).encode() + b"\n")
    with selectors.DefaultSelector() as writable:
        writable.register(stdin, selectors.EVENT_WRITE)
        while data:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not writable.select(remaining):
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                data = data[os.write(stdin.fileno(), data):]
            except BlockingIOError:
                continue
            except BrokenPipeError:
                raise BenchmarkError("Pi closed its prompt input.") from None


def rpc_development(command, work, env, prompts, events, *, auto=None, pi_timeout=PI_TIMEOUT, long_prompt=False):
    deadline = time.monotonic() + pi_timeout
    with subprocess.Popen(command, cwd=work, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE if auto is not None else subprocess.DEVNULL,
                          start_new_session=True) as child, selectors.DefaultSelector() as selector:
        if long_prompt:
            os.set_blocking(child.stdin.fileno(), False)
        final_phase = False
        edited = False
        final_bash = False
        approved = None
        streams = [child.stdout, child.stderr] if auto is not None else [child.stdout]
        pending = {stream: b"" for stream in streams}
        for stream in streams:
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ)

        def wait_event(kind, request_id=None):
            nonlocal approved, edited, final_bash
            while True:
                for stream in streams:
                    while b"\n" in pending[stream]:
                        raw, pending[stream] = pending[stream].split(b"\n", 1)
                        line = raw.decode(errors="replace")
                        try:
                            event = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(event, dict):
                            continue
                        event_type = event.get("type")
                        if stream is child.stderr:
                            auto_id = event.get("id")
                            if event.get("nonce") != auto.nonce or type(auto_id) is not int or auto_id < 1:
                                continue
                            if event_type == "benchmark_auto_request":
                                accepted = final_phase and edited and final_bash and kind == "agent_end" and auto.verify()
                                approved = auto_id if accepted else None
                                try:
                                    auto.reply(auto_id, accepted)
                                except OSError:
                                    approved = None
                            elif event_type == "benchmark_auto_accepted" and final_phase and kind == "agent_end" and approved == auto_id:
                                raise AutoAccepted
                            continue
                        if event_type == "tool_execution_end" and not event.get("isError"):
                            name = event.get("toolName")
                            if name in ("write", "edit"):
                                edited = True
                                final_bash = False
                            elif name == "bash":
                                details = (event.get("result") or {}).get("details") or {}
                                final_bash = final_phase and details.get("benchmarkBash") is True and details.get("exitCode") == 0
                        # A long agent_end event can include the initial log again.
                        message = event.get("message")
                        if long_prompt and event_type == "agent_end":
                            events.write('{"type":"agent_end"}\n')
                        elif not (long_prompt and isinstance(message, dict) and message.get("role") == "user"):
                            events.write(line + "\n")
                        if event_type == kind and (request_id is None or event.get("id") == request_id):
                            return event
                if not selector.get_map():
                    raise BenchmarkError("Pi ended before completing a development phase.")
                remaining = deadline - time.monotonic()
                ready = selector.select(remaining) if remaining > 0 else []
                if not ready:
                    raise subprocess.TimeoutExpired(command, pi_timeout)
                for key, _ in ready:
                    stream = key.fileobj
                    while True:
                        try:
                            chunk = os.read(stream.fileno(), 65536)
                        except BlockingIOError:
                            break
                        if not chunk:
                            selector.unregister(stream)
                            break
                        pending[stream] += chunk

        try:
            ready_file = Path(env["TMPDIR"]) / "guard-ready"
            start_deadline = min(deadline, time.monotonic() + 30)
            while not ready_file.is_file():
                if child.poll() is not None or time.monotonic() >= start_deadline:
                    raise BenchmarkError("Pi exited before the benchmark guard was ready.")
                time.sleep(0.02)
            for index, prompt in enumerate(prompts, 1):
                request_id = f"phase_{index}"
                final_phase = index == len(prompts)
                final_bash = False
                if auto is not None and final_phase:
                    auto.ready.touch(exist_ok=False)
                events.write(json.dumps({"type": "benchmark_stage", "name": request_id}) + "\n")
                request = {"id": request_id, "type": "prompt", "message": prompt}
                if long_prompt:
                    send_rpc_prompt(child.stdin, request, deadline, command, pi_timeout)
                else:
                    child.stdin.write(json.dumps(request).encode() + b"\n")
                    child.stdin.flush()
                response = wait_event("response", request_id)
                if not response.get("success"):
                    raise BenchmarkError("Pi rejected a development phase.")
                wait_event("agent_end")
            child.stdin.close()
            return child.wait(timeout=5)
        except AutoAccepted:
            child.stdin.close()
            if child.wait(timeout=5) != AUTO_EXIT or submission_source(auto.script) != auto.accepted_source:
                raise BenchmarkError("The automatically checked submission changed before exit.")
            auto.stopped = 1
            return 0
        finally:
            stop_group(child)


def relative_file(work, name):
    rel = Path(name)
    if not rel.parts or rel.is_absolute() or ".." in rel.parts or rel.as_posix() != name:
        raise BenchmarkError("Invalid benchmark fixture filename.")
    return work / rel


def safe_artifacts(work, task):
    artifacts = {}
    total = 0
    for name in task.get("artifacts", ()):
        path = relative_file(work, name)
        try:
            metadata = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            continue
        if metadata.st_size > OUTPUT_LIMIT or total + metadata.st_size > ARTIFACT_LIMIT:
            continue
        if path.resolve() != path:
            continue
        try:
            value = path.read_text(encoding="utf-8")
        except UnicodeError:
            continue
        if re.search(r"(?i)(/Users/[^/\s]+|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
                     r"\b(?:sk-|ghp_|github_pat_)[A-Za-z0-9_]{16,})", value):
            continue
        artifacts[name] = value
        total += metadata.st_size
    return artifacts


def render_guard(config, working_context=None, counters=None):
    template = AUTO_GUARD if config.get("auto") else GUARD
    source = template.replace("BENCHMARK_CONFIG", json.dumps(config))
    if working_context is None:
        return source
    hook = WORKING_CONTEXT_HOOK.replace("COUNTER_FILE", json.dumps(str(counters)))
    module = working_context.read_text(encoding="utf-8")
    projection = {
        "working-v2.mjs": ('import { projectWorking } from "./working-context.mjs";', "projectWorkingV2"),
        "adaptive-context.mjs": ('import { projectWorking as compressPhase } from "./working-context.mjs";',
                                 "projectAdaptive"),
    }.get(working_context.name)
    if projection:
        # The sandbox permits loading just the generated extension.
        dependency = working_context.with_name("working-context.mjs").read_text(encoding="utf-8")
        expected_import, function = projection
        first, _, body = module.partition("\n")
        if first.strip() != expected_import:
            raise BenchmarkError("The working context hook failed in Pi.")
        if function == "projectAdaptive":
            dependency = dependency.replace("export function projectWorking(", "function compressPhase(", 1)
        module = dependency + "\n" + body
        hook = hook.replace("projectWorking(", function + "(")
    return module + "\n" + source.replace(
        "  const cwd =", hook + "  const cwd =", 1,
    )


def read_projection_counts(path, turns):
    try:
        counts = json.loads(path.read_text(encoding="utf-8"))
        calls, changes = counts["projection_calls"], counts["projection_changes"]
    except (OSError, ValueError, KeyError, TypeError):
        raise BenchmarkError("The working context hook did not report valid counters.") from None
    if not (type(calls) is int and type(changes) is int and calls >= max(1, turns) and 0 <= changes <= calls):
        raise BenchmarkError("The working context hook did not report valid counters.")
    return {"projection_calls": calls, "projection_changes": changes}


def benchmark_task(launcher, task_id, task, temp, extension, guidance, development=False, effort="low",
                   *, working_context=None, auto_check=False, pi_timeout=PI_TIMEOUT):
    work = temp / "project"
    work.mkdir()
    runtime = temp / "runtime"
    runtime.mkdir()
    script = work / "main.py"
    fixtures = task.get("files", {})
    for name, content in fixtures.items():
        path = relative_file(work, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    writable = task.get("writable", ("main.py",))
    immutable = tuple(name for name in fixtures if name not in writable)
    guard = temp / "restrict-benchmark-files.ts"
    prompt = task.get("stage_prompt", task["prompt"]) if development else task["prompt"]
    prompts = [prompt, *task.get("followups", ())] if development else [prompt]
    limits = pi_permissions(launcher, runtime, [relative_file(work, name) for name in writable], development)
    command = pi_command(launcher, guard, prompt, bool(fixtures), extension, guidance, development, effort)
    env = client_env(runtime)
    if development:
        command, env = development_launcher(command, runtime)
    command = limits + command
    config = {"files": list(fixtures), "writable": list(writable), "state": bool(extension), "effort": effort}
    timed_out = False
    errors = ""
    stages = [] if development else None
    auto = AutoCheck(runtime, task_id, task, work, script, fixtures, immutable) if development and auto_check else None
    shell = (development_shell(runtime, work, immutable, auto_nonce=auto.nonce if auto else None)
             if development else nullcontext(None))
    with shell as socket_path, tempfile.TemporaryFile(mode="w+t", encoding="utf-8", errors="replace") as events:
        config["socket"] = str(socket_path) if socket_path else None
        config["ready"] = str(runtime / "guard-ready")
        if auto is not None:
            config["auto"] = auto.config()
        counters = runtime / "projections.json"
        guard.write_text(render_guard(config, working_context, counters), encoding="utf-8")
        with sample_host() as host_samples:
            log_start = gateway_log_position(GATEWAY_LOG)
            gateway_start = gateway_snapshot()
            start = time.monotonic()
            try:
                if development:
                    options = {"long_prompt": True} if task.get("long_prompt_bytes") else {}
                    returncode = rpc_development(command, work, env, prompts, events, auto=auto,
                                                 pi_timeout=pi_timeout, **options)
                else:
                    returncode = run_process(command, work, client_env(runtime), pi_timeout,
                                             stdin=subprocess.DEVNULL, stdout=events, stderr=subprocess.DEVNULL).returncode
            except subprocess.TimeoutExpired:
                timed_out = True
            except BenchmarkError as error:
                errors = str(error)
            seconds = time.monotonic() - start
            log_end = gateway_log_position(GATEWAY_LOG)
            gateway_end = gateway_snapshot()
        events.seek(0)
        context_metrics = ContextMetrics(work)
        metrics, tools, verified = read_metrics(events, stages, context_metrics)
    if auto is not None:
        metrics["auto_checks"] = auto.checked
        metrics["auto_stops"] = auto.stopped
    if working_context is not None:
        metrics.update(read_projection_counts(counters, metrics["turns"]))
    metrics["seconds"] = round(seconds, 3)
    metrics.update(gateway_window_metrics(gateway_start, gateway_end))
    host = summarize_host(host_samples)
    host["gateway_completions"] = gateway_completions(GATEWAY_LOG, log_start, log_end, metrics["turns"])
    result = {"id": task_id, "version": task["version"], "passed": False, "checks": [],
              "metrics": metrics, "tools": tools, "host": host,
              "context_metrics": context_metrics.summarize(), "error": ""}
    if development:
        result["stages"] = stages
    captured = []
    if timed_out:
        metrics["timeouts"] += 1
        result["error"] = "Pi timed out."
    elif errors:
        metrics["errors"] += 1
        result["error"] = errors
    elif returncode == 78 and extension:
        raise BenchmarkError("The step_state tool was not active in Pi.")
    elif returncode == 80:
        raise BenchmarkError("Pi did not activate the requested thinking effort.")
    elif returncode == 81 and working_context is not None:
        raise BenchmarkError("The working context hook failed in Pi.")
    elif returncode or not verified or metrics["errors"]:
        metrics["errors"] = max(metrics["errors"], 1)
        result["error"] = "Pi exited without a verified successful model response."
    elif not script.is_file() or script.is_symlink() or script.stat().st_nlink != 1 or (
        not any(tools.get(name) for name in ("write", "edit", "bash"))
    ):
        result["error"] = "Pi did not produce main.py."
    else:
        original_fixtures(work, fixtures, immutable)
        source = submission_source(script) if auto is not None else None
        if auto is not None and auto.stopped and source != auto.accepted_source:
            raise BenchmarkError("The automatically checked submission changed before final validation.")
        checks = check_submission(task, work, script, immutable, source, captured, metrics,
                                  browser=task_id == "browser-report")
        result["checks"] = [
            {"name": check["name"], "passed": check["passed"],
             "error": "" if check["passed"] else "Program failed validation."}
            for check in checks
        ]
        result["passed"] = checks_passed(checks)
        if auto is not None and auto.stopped and submission_source(script) != source:
            result["passed"] = False
            result["error"] = "The source changed during final validation."
        if auto is not None and auto.stopped and task_id == "browser-report" and captured != [auto.accepted_stdout]:
            result["passed"] = False
            result["error"] = "The browser patch changed during final validation."
    products = safe_artifacts(work, task) if development else {}
    if task_id == "browser-report":
        # Never accept browser changes from an agent-controlled workspace file.
        products.pop("browser-patches.json", None)
        if result["passed"] and len(captured) == 1 and "main.py" in products:
            products["browser-patches.json"] = captured[0]
    return result, products


def save_report(output, report):
    with output.with_suffix(".tmp").open("w") as temporary:
        json.dump(report, temporary, indent=2)
        temporary.write("\n")
    output.with_suffix(".tmp").replace(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--suite", choices=("dev", "smoke"), default="dev")
    parser.add_argument("--effort", choices=("low", "high"), default="low")
    parser.add_argument("--artifacts-output", type=Path)
    parser.add_argument("--pi-timeout", type=int, default=PI_TIMEOUT, help="Seconds per Pi task, up to 600")
    parser.add_argument("--auto-check", action="store_true", help="Stop classic or adaptive development after verified readiness")
    parser.add_argument("--bash-broker", type=Path, help=argparse.SUPPRESS)
    profiles = parser.add_mutually_exclusive_group()
    profiles.add_argument("--extension", type=Path, help="Optional trusted context extension")
    profiles.add_argument("--working-context", type=Path, help="Trusted working-context.mjs module")
    parser.add_argument("--guidance", type=Path, help="Optional checkpoint guidance extension")
    if sys.argv[1:2] == ["--bash-broker"] and len(sys.argv) == 3:
        bash_broker(Path(sys.argv[2]))
        return
    arguments = parser.parse_args()
    if arguments.guidance and not arguments.extension:
        parser.error("--guidance requires --extension")
    if not 1 <= arguments.pi_timeout <= PI_TIMEOUT:
        parser.error("--pi-timeout must be between 1 and 600")
    if arguments.auto_check:
        adaptive = arguments.working_context and arguments.working_context.name == "adaptive-context.mjs"
        if arguments.suite != "dev" or arguments.extension or (arguments.working_context and not adaptive):
            parser.error("--auto-check requires classic development or adaptive development")
    with benchmark_lock(BENCHMARK_LOCK):
        run_benchmark(arguments)


def run_benchmark(arguments):
    development = arguments.suite == "dev"
    if development:
        from dev_tasks import TASKS
    else:
        from tasks import TASKS
    output = arguments.output.resolve()
    extension = arguments.extension.resolve(strict=True) if arguments.extension else None
    guidance = arguments.guidance.resolve(strict=True) if arguments.guidance else None
    working_context = arguments.working_context.resolve(strict=True) if arguments.working_context else None
    harness = "working" if working_context is not None else "classic"
    if working_context:
        harness = {"working-v2.mjs": "working-v2", "adaptive-context.mjs": "adaptive"}.get(working_context.name, harness)
    if extension:
        harness = "guided" if guidance else "state"
    launcher = shutil.which("pi-qwen4-remote")
    if not launcher or not Path(SANDBOX).is_file():
        raise BenchmarkError("Run on macOS with the remote Pi wrapper and sandbox-exec installed.")
    pi = Path.home() / ".local/share/pi-qwen4/pi/bin/pi"
    if not pi.is_file():
        raise BenchmarkError("The wrapper's pinned Pi installation was not found.")
    initial = verify_server()
    stamp = datetime.now(timezone.utc)
    report = {
        "id": stamp.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8],
        "timestamp": stamp.isoformat(), "model": MODEL, "fork": VARIANT,
        "harness": harness, "suite": arguments.suite, "context": CONTEXT,
        "settings": {
            "effort": arguments.effort, "max_tokens": 16384, "memory": initial["memory"],
            "pi_version": subprocess.check_output([str(pi), "--version"], text=True, timeout=15).strip(),
            "no_session": True, "extension_discovery": False, "sampling": "server defaults",
            "initial_server_paused": initial["paused"], "warmup": "none",
            "cache_policy": "server defaults; no cache reset",
            "seconds": ("wall clock for Pi, including in-turn readiness checks; excludes final checks and preflight"
                        if arguments.auto_check else "wall clock for the Pi process; excludes checks and preflight"),
            "refusals": "heuristic based on final assistant text beginning with an explicit refusal",
            "pi_timeout_seconds": arguments.pi_timeout, "test_timeout_seconds": TEST_TIMEOUT,
        },
        "tasks": [],
    }
    if arguments.auto_check:
        report["settings"]["auto_check"] = True
    output.parent.mkdir(parents=True, exist_ok=True)
    artifacts = {"id": report["id"], "tasks": {}}
    with tempfile.TemporaryDirectory(prefix="pi-context-", dir="/private/tmp") as folder:
        temp = Path(folder).resolve()
        verify_sandbox(temp)
        for task_id, task in TASKS.items():
            if task_id != Path(task_id).name or task_id in ("", ".", ".."):
                raise BenchmarkError("Invalid task identifier.")
            if verify_server()["memory"] != initial["memory"]:
                raise BenchmarkError("Gateway memory changed during the benchmark.")
            scratch = temp / task_id
            scratch.mkdir()
            print(f"Running {task_id}", flush=True)
            result, product = benchmark_task(
                launcher, task_id, task, scratch, extension, guidance, development, arguments.effort,
                working_context=working_context, auto_check=arguments.auto_check, pi_timeout=arguments.pi_timeout,
            )
            current_size = sum(len(value.encode()) for files in artifacts["tasks"].values() for value in files.values())
            if product and current_size + sum(len(value.encode()) for value in product.values()) <= ARTIFACT_LIMIT:
                artifacts["tasks"][task_id] = product
            if arguments.artifacts_output:
                save_report(arguments.artifacts_output, artifacts)
            report["tasks"].append(result)
            save_report(output, report)
            print(f"{task_id}: {'passed' if result['passed'] else 'failed'}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except BenchmarkError as error:
        raise SystemExit(str(error)) from None
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        raise SystemExit("Benchmark setup or execution failed.") from None
