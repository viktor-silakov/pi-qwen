import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from bench import (
    GATEWAY_LOG_LIMIT,
    BenchmarkError,
    benchmark_lock,
    gateway_completions,
    gateway_log_position,
    gpu_utilization,
    main,
    sample_host,
    summarize_host,
)


class HostTests(unittest.TestCase):
    def test_cpu_weighting_and_peak_aggregates_with_missing_samples(self):
        samples = [
            ((100, 100, 100, 100), 1.2, 10.25, 1, 20),
            (None, None, None, None, None),
            ((120, 120, 160, 100), 2.55, 11.5, 2, 80),
            ((129, 120, 161, 100), 1.8, 10.75, 1, None),
        ]
        self.assertEqual(summarize_host(samples), {
            "samples": 3,
            "cpu_avg_pct": 44.55,
            "cpu_peak_pct": 90.0,
            "gpu_avg_pct": 50.0,
            "gpu_peak_pct": 80,
            "load1_peak": 2.55,
            "swap_peak_mb": 11.5,
            "swap_growth_mb": 1.25,
            "memory_pressure_peak": 2,
        })

    def test_cpu_wraps_and_idle_intervals_are_valid(self):
        end = 2 ** 32 - 1
        samples = [
            ((end, 0, 100, 0), None, None, None, None),
            ((0, 0, 109, 0), None, 1.0, None, None),
            ((0, 0, 119, 0), None, 1.0, None, None),
        ]
        summary = summarize_host(samples)
        self.assertEqual(summary["cpu_avg_pct"], 5.0)
        self.assertEqual(summary["cpu_peak_pct"], 10.0)
        self.assertIsNone(summary["swap_growth_mb"])

    def test_short_task_samples_both_endpoints_and_tolerates_failure(self):
        baseline = ((100, 100, 100, 100), 2.0, 0.0, 1, None)
        with patch("bench.read_host_sample", side_effect=[baseline, OSError]):
            with sample_host() as samples:
                self.assertEqual(samples, [baseline])
            self.assertEqual(summarize_host(samples)["samples"], 1)
            self.assertIsNone(summarize_host(samples)["cpu_avg_pct"])
        empty = summarize_host([])
        self.assertEqual(empty.pop("samples"), 0)
        self.assertTrue(all(value is None for value in empty.values()))

    def test_periodic_sample_runs_before_task_exit(self):
        sampled = threading.Event()

        def read_sample():
            if threading.current_thread() is not threading.main_thread():
                sampled.set()
            return None, 2.0, None, None, None

        with patch("bench.read_host_sample", side_effect=read_sample):
            with sample_host(interval=0.01) as samples:
                self.assertTrue(sampled.wait(1))
        self.assertGreaterEqual(len(samples), 3)

    def test_gpu_reads_only_device_utilization_and_times_out(self):
        data = b'{"GPU Activity %"=99,"Device Utilization %"=21,"Renderer Utilization %"=9}'
        completed = subprocess.CompletedProcess(["ioreg"], 0, stdout=data)
        with patch("bench.subprocess.run", return_value=completed) as process:
            self.assertEqual(gpu_utilization(), 21)
            self.assertEqual(process.call_args.kwargs["timeout"], 0.5)
        with patch("bench.subprocess.run", side_effect=subprocess.TimeoutExpired(["ioreg"], 0.5)):
            self.assertIsNone(gpu_utilization())
        with patch("bench.subprocess.run", return_value=subprocess.CompletedProcess(["ioreg"], 0, stdout=b"no stats")):
            self.assertIsNone(gpu_utilization())

    def test_lock_excludes_independent_handles_and_is_released_on_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bench.lock"
            with self.assertRaisesRegex(RuntimeError, "while running"):
                with benchmark_lock(path):
                    with self.assertRaisesRegex(BenchmarkError, "Another benchmark is running on this host."):
                        with benchmark_lock(path):
                            self.fail("a second handle acquired the lock")
                    raise RuntimeError("while running")
            with benchmark_lock(path):
                self.assertTrue(path.is_file())

    def test_main_acquires_lock_before_running_benchmark_and_broker_bypasses_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bench.lock"
            with (
                patch("bench.BENCHMARK_LOCK", path),
                patch.object(sys, "argv", ["bench.py", "--output", "result.json"]),
                patch("bench.run_benchmark") as execute,
            ):
                with benchmark_lock(path):
                    with self.assertRaisesRegex(BenchmarkError, "Another benchmark is running on this host."):
                        main()
                    execute.assert_not_called()
                main()
                execute.assert_called_once()
            with (
                patch.object(sys, "argv", ["bench.py", "--bash-broker", "config.json"]),
                patch("bench.bash_broker") as broker,
                patch("bench.benchmark_lock") as lock,
            ):
                main()
                broker.assert_called_once_with(Path("config.json"))
                lock.assert_not_called()

    def test_gateway_completions_only_count_successful_posts_in_window(self):
        success = b'client [date] "POST /v1/chat/completions HTTP/1.1" 200 -\n'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "server.log"
            path.write_bytes(success)
            start = gateway_log_position(path)
            with path.open("ab") as stream:
                stream.write(success)
                stream.write(b'client [date] "POST /v1/chat/completions HTTP/1.0" 200 87\n')
                stream.write(b'client [date] "POST /v1/chat/completions HTTP/1.1" 429 -\n')
                stream.write(b'client [date] "GET /v1/chat/completions HTTP/1.1" 200 -\n')
                stream.write(b'client [date] "POST /v1/other HTTP/1.1" 200 -\n')
            end = gateway_log_position(path)
            with path.open("ab") as stream:
                stream.write(success)
            self.assertEqual(gateway_completions(path, start, end, turns=2), 2)
            self.assertIsNone(gateway_completions(path, end, end, turns=1))
            self.assertEqual(gateway_completions(path, end, end, turns=0), 0)

    def test_gateway_completions_is_unavailable_on_rotation_truncation_and_excess(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "server.log"
            self.assertIsNone(gateway_log_position(path))
            path.write_bytes(b"initial log entry\n")
            start = gateway_log_position(path)
            path.write_bytes(b"short\n")
            self.assertIsNone(gateway_completions(path, start, gateway_log_position(path), turns=1))
            path.write_bytes(b"other data after same-inode truncation\n")
            self.assertIsNone(gateway_completions(path, start, gateway_log_position(path), turns=1))
            start = gateway_log_position(path)
            path.rename(path.with_name("server.previous.log"))
            path.write_bytes(b"a newly created log file\n")
            self.assertIsNone(gateway_completions(path, start, gateway_log_position(path), turns=1))
            start = gateway_log_position(path)
            with path.open("ab") as stream:
                stream.write(b"x" * (GATEWAY_LOG_LIMIT + 1))
            self.assertIsNone(gateway_completions(path, start, gateway_log_position(path), turns=1))


if __name__ == "__main__":
    unittest.main()
