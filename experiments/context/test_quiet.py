from contextlib import redirect_stderr, redirect_stdout
import fcntl
from io import StringIO
import json
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import quiet
from run import HOST_PREFLIGHT_SETTINGS


WARM = {"active": False, "ready": True, "paused": False,
        "context": 1_048_576, "memory": "24G", "generation": 2}
SAMPLE = (None, 1, 0, 1, 20)


class QuietTests(unittest.TestCase):
    def sample_window(self, statuses, samples=None, cpus=None, locks=None):
        clock = Mock(value=0)
        clock.sleep.side_effect = lambda duration: setattr(clock, "value", clock.value + duration)
        clock.monotonic.side_effect = lambda: clock.value
        bench = {
            "read_host_sample": Mock(side_effect=samples or [SAMPLE] * len(statuses)),
            "gateway_snapshot": Mock(side_effect=statuses),
            "summarize_host": Mock(side_effect=[{"cpu_avg_pct": cpu} for cpu in cpus or [40] * (len(statuses) - 1)]),
            "BENCHMARK_LOCK": Path("benchmark.lock"),
            "CONTEXT": WARM["context"],
        }
        with (patch.object(quiet, "time", clock),
              patch.object(quiet, "benchmark_idle", side_effect=locks or [True] * len(statuses)),
              redirect_stdout(StringIO()) as output, redirect_stderr(StringIO())):
            code = quiet.wait_for_window(bench, HOST_PREFLIGHT_SETTINGS, 2 * (len(statuses) - 1), "24G")
        return code, [json.loads(line)["streak"] for line in output.getvalue().splitlines()]

    def test_three_samples_ignore_volatile_gateway_fields(self):
        self.assertEqual(self.sample_window([WARM | {"uptime": tick} for tick in range(4)]), (0, [1, 2, 3]))

    def test_gateway_restart_or_cold_gateway_resets_streak(self):
        self.assertEqual(self.sample_window([WARM, WARM, WARM | {"generation": 3}, WARM]), (1, [1, 0, 0]))
        for status in ({"active": True}, {"ready": False}, {"paused": True}, {"memory": "26G"},
                       {"generation": None}, {"context": 8192}):
            with self.subTest(status=status):
                self.assertEqual(self.sample_window([WARM | status] * 4), (1, [0, 0, 0]))

    def test_busy_host_or_unavailable_metric_breaks_streak(self):
        for sample in ((None, 1, 0, 0, 20), (None, 1, 0, 2, 20), (None, 1, 0, 1, 51),
                       (None, 1, 0, 1, None), OSError("unavailable")):
            with self.subTest(sample=sample):
                self.assertEqual(self.sample_window([WARM] * 4, [SAMPLE, SAMPLE, sample, SAMPLE]), (1, [1, 0, 1]))
        self.assertEqual(self.sample_window([WARM] * 4, cpus=[40, 81, 40]), (1, [1, 0, 1]))
        self.assertEqual(self.sample_window([WARM] * 4, locks=[True, True, False, True]), (1, [1, 0, 0]))

    def test_lock_checks_missing_held_and_symlink_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            lock = Path(temp) / "benchmark.lock"
            self.assertTrue(quiet.benchmark_idle(lock))
            with lock.open("w") as handle:
                self.assertTrue(quiet.benchmark_idle(lock))
                fcntl.flock(handle, fcntl.LOCK_EX)
                self.assertFalse(quiet.benchmark_idle(lock))
            link = lock.with_name("link")
            link.symlink_to(lock)
            self.assertFalse(quiet.benchmark_idle(link))

    def test_cli_command_carries_timeout_grace_and_handles_transport_error(self):
        with patch.object(quiet.subprocess, "run", return_value=Mock(returncode=0)) as execute:
            self.assertEqual(quiet.main(["--tunnel", "devbox", "--memory", "24G", "--timeout", "90"]), 0)
            self.assertEqual(execute.call_args.args[0][:4], ["vsterm", "run", "devbox", "--"])
            self.assertEqual(execute.call_args.kwargs["timeout"], 105)
            self.assertEqual(execute.call_args.kwargs["stdin"], subprocess.DEVNULL)
        with (patch.object(quiet.subprocess, "run", side_effect=subprocess.TimeoutExpired("vsterm", 105)),
              redirect_stderr(StringIO())):
            self.assertEqual(quiet.main(["--tunnel", "devbox"]), 1)

    def test_remote_payload_runs_without_local_imports(self):
        source = f"""
import time
from pathlib import Path
clock = 0
def monotonic():
    return clock
def sleep(duration):
    global clock
    clock += duration
time.monotonic = monotonic
time.sleep = sleep
CONTEXT = {WARM["context"]}
BENCHMARK_LOCK = Path("benchmark.lock")
def read_host_sample():
    return {SAMPLE!r}
def summarize_host(samples):
    return {{"cpu_avg_pct": 40}}
def gateway_snapshot():
    return {WARM!r}
"""
        command = shlex.split(quiet.remote_command(source, HOST_PREFLIGHT_SETTINGS, 8, "24G"))
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(command, cwd=directory, text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([json.loads(line)["streak"] for line in result.stdout.splitlines()], [1, 2, 3])
