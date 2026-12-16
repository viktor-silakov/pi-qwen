from contextlib import nullcontext
from http.client import IncompleteRead
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import call, patch

import bench


WARM = {
    "active": False,
    "ready": True,
    "paused": False,
    "memory": "26G",
    "context": 1_048_576,
    "generation": 10,
}


class GatewayWindowTests(unittest.TestCase):
    def test_snapshot_uses_bounded_status_read_and_only_valid_metadata(self):
        metadata = WARM | {"memory": " 26g ", "extra": "ignored", "context": True, "generation": -1}
        with patch.object(bench, "request", return_value=metadata) as request:
            snapshot = bench.gateway_snapshot()
        request.assert_called_once_with("/status", timeout=bench.GATEWAY_STATUS_TIMEOUT)
        self.assertEqual(snapshot, {"active": False, "ready": True, "paused": False, "memory": "26G"})

    def test_snapshot_failure_is_open(self):
        for error in (TimeoutError(), IncompleteRead(b""), ValueError()):
            with self.subTest(error=type(error)), patch.object(bench, "request", side_effect=error):
                self.assertEqual(bench.gateway_snapshot(), {})
        with patch.object(bench, "request", return_value=["unexpected response"]):
            self.assertEqual(bench.gateway_snapshot(), {})

    def test_clean_window_and_active_after_are_not_preexisting_overlap(self):
        expected = {"gateway_overlap": 0, "gateway_restart": 0, "gateway_unverified": 0}
        self.assertEqual(bench.gateway_window_metrics(WARM, WARM), expected)
        self.assertEqual(bench.gateway_window_metrics(WARM, WARM | {"active": True}), expected)
        self.assertEqual(
            bench.gateway_window_metrics(WARM | {"active": True}, WARM),
            expected | {"gateway_overlap": 1},
        )

    def test_wake_or_restart_or_configuration_change(self):
        for change in ({"generation": 11}, {"memory": "28G"}, {"context": 524_288}):
            with self.subTest(change=change):
                self.assertEqual(
                    bench.gateway_window_metrics(WARM, WARM | change),
                    {"gateway_overlap": 0, "gateway_restart": 1, "gateway_unverified": 0},
                )
        for cold in ({"paused": True}, {"ready": False}):
            with self.subTest(cold=cold):
                self.assertEqual(
                    bench.gateway_window_metrics(WARM | cold, WARM),
                    {"gateway_overlap": 0, "gateway_restart": 1, "gateway_unverified": 0},
                )

    def test_incomplete_evidence_does_not_discard_observed_overlap_or_restart(self):
        self.assertEqual(
            bench.gateway_window_metrics({}, WARM),
            {"gateway_overlap": 0, "gateway_restart": 0, "gateway_unverified": 1},
        )
        self.assertEqual(
            bench.gateway_window_metrics({"active": True, "paused": True}, {}),
            {"gateway_overlap": 1, "gateway_restart": 1, "gateway_unverified": 1},
        )
        self.assertEqual(
            bench.gateway_window_metrics({"generation": 10}, {"generation": 11}),
            {"gateway_overlap": 0, "gateway_restart": 1, "gateway_unverified": 1},
        )

    def test_benchmark_reads_log_then_status_and_times_only_pi_for_both_suites(self):
        for development in (False, True):
            with self.subTest(development=development), tempfile.TemporaryDirectory() as directory:
                timeline = []
                clock = [0.0]

                def log_checkpoint(path):
                    timeline.append("log")
                    return None

                def snapshot():
                    timeline.append("status")
                    clock[0] += 0.75
                    return WARM | {"active": timeline.count("status") == 1}

                def process(*args, **kwargs):
                    timeline.append("pi")
                    clock[0] += 2.5
                    if development:
                        return 0
                    return subprocess.CompletedProcess([], returncode=0)

                with (
                    patch.object(bench, "sample_host", return_value=nullcontext([])),
                    patch.object(bench, "development_shell", return_value=nullcontext(None)),
                    patch.object(bench, "development_launcher", return_value=([], {})),
                    patch.object(bench, "pi_permissions", return_value=[]),
                    patch.object(bench, "pi_command", return_value=[]),
                    patch.object(bench, "client_env", return_value={}),
                    patch.object(bench, "gateway_log_position", side_effect=log_checkpoint) as positions,
                    patch.object(bench, "gateway_snapshot", side_effect=snapshot) as statuses,
                    patch.object(bench, "run_process", side_effect=process),
                    patch.object(bench, "rpc_development", side_effect=process),
                    patch.object(bench.time, "monotonic", side_effect=lambda: clock[0]),
                ):
                    result, _ = bench.benchmark_task(
                        "wrapper", "example", {"prompt": "example", "version": "1"},
                        Path(directory), None, None, development,
                    )
                self.assertEqual(statuses.call_count, 2)
                self.assertEqual(positions.call_args_list, [call(bench.GATEWAY_LOG), call(bench.GATEWAY_LOG)])
                self.assertEqual(timeline, ["log", "status", "pi", "log", "status"])
                self.assertEqual(result["metrics"]["seconds"], 2.5)
                self.assertEqual(result["metrics"]["gateway_overlap"], 1)
                self.assertEqual(result["metrics"]["gateway_restart"], 0)
                self.assertEqual(result["metrics"]["gateway_unverified"], 0)
                self.assertNotIn("generation", result["metrics"])
                self.assertNotIn("active", result["host"])


if __name__ == "__main__":
    unittest.main()
