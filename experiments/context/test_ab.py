"""Scheduling and persistence tests with the remote measurement mocked."""
import argparse
from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ab


def result(number, harness, suite, *, pressure=1, memory="balanced"):
    ids = ab.compare.holdout.TASKS if suite == "dev" else range(4)
    tasks = []
    for task_id in ids:
        tasks.append({"id": str(task_id), "version": "1", "passed": True,
                      "checks": [{"name": "example", "passed": True}],
                      "metrics": {"turns": 1, "errors": 0, "timeouts": 0},
                      "host": {"samples": 2, "gateway_completions": 1, "memory_pressure_peak": pressure}})
    data = {"id": f"result-{number}", "suite": suite, "harness": harness, "model": "qwen4-test",
            "fork": "local/test", "context": 1_048_576, "timestamp": "2026-01-01T00:00:00Z",
            "host_preflight": {"status": "ready"}, "tasks": tasks,
            "settings": {"effort": "low", "initial_server_paused": False, "pi_version": "1.10", "memory": memory,
                         "sampling": "server defaults", "max_tokens": 16_384}}
    products = {"duplicate-files": {"main.py": b"print(1)\n"}} if suite == "dev" else {}
    return data, products


class ABTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.options = argparse.Namespace(tunnel="devbox", a="classic", b="state", effort="low", history=None,
                                          rounds=2, attempts=4, until=100)
        self.measurements = []
        self.comparison = {"decision": "rejected", "keep": False, "reasons": ["efficiency"],
                           "search": {"deltas": {"total_tokens_pct": 2}}}
        self.analysis = patch.object(ab.compare, "analyse", return_value=self.comparison)
        self.analyse = self.analysis.start()
        self.addCleanup(self.analysis.stop)

    def collect(self, provide, clock=lambda: 1):
        def measure(tunnel, harness, suite, effort):
            self.measurements.append((harness, suite, effort))
            self.assertEqual(tunnel, "devbox")
            return provide(len(self.measurements), harness, suite)

        with patch.object(ab.run, "measure", side_effect=measure), redirect_stderr(StringIO()):
            return ab.collect(self.options, clock=clock, state_root=self.root)

    def test_counterbalances_attempts_and_saves_both_sides_of_a_rejected_pair(self):
        summary = self.collect(lambda number, harness, suite: result(number, harness, suite, pressure=2 if number == 4 else 1))
        self.assertEqual(summary["clean_pairs"], 2)
        self.assertEqual(summary["stop_reason"], "target_reached")
        self.assertEqual([(harness, suite) for harness, suite, _ in self.measurements], [
            ("classic", "dev"), ("classic", "smoke"), ("state", "dev"), ("state", "smoke"),
            ("state", "dev"), ("state", "smoke"), ("classic", "dev"), ("classic", "smoke"),
            ("classic", "dev"), ("classic", "smoke"), ("state", "dev"), ("state", "smoke"),
        ])
        rejected, *accepted = summary["attempts"]
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(rejected["reasons"], ["b/smoke status · contended"])
        self.assertEqual([attempt["status"] for attempt in accepted], ["accepted", "accepted"])
        history = Path(summary["history"])
        self.assertEqual(len(list(history.glob("*.json"))), 12)
        for attempt in summary["attempts"]:
            self.assertNotEqual(attempt["sides"]["a"]["round_id"], attempt["sides"]["b"]["round_id"])
            for side in attempt["sides"].values():
                for item in side["runs"]:
                    data = json.loads((history / item["file"]).read_text(encoding="utf-8"))
                    self.assertEqual(data["ab_pair_id"], attempt["id"])
                    self.assertEqual(data["round_id"], side["round_id"])
        args = self.analyse.call_args.args[0]
        self.assertEqual((args.a, args.b), tuple([attempt["sides"][side]["round_id"] for attempt in accepted] for side in ("a", "b")))
        self.assertEqual(args.artifacts, history.parent / "artifacts")
        self.assertEqual(len(list(args.artifacts.glob("*/duplicate-files/main.py"))), 6)
        self.assertFalse(args.gateway_only)
        self.assertFalse((history.parent / "report.html").exists())
        self.assertEqual(json.loads(Path(summary["summary"]).read_text())["comparison"], self.comparison)

    def test_deadline_saves_running_suite_and_never_starts_next_one(self):
        summary = self.collect(result, clock=lambda: 1 if not self.measurements else 101)
        self.assertEqual(len(self.measurements), 1)
        self.assertEqual(summary["stop_reason"], "deadline")
        self.assertEqual(summary["attempts"][0]["status"], "incomplete")
        self.assertEqual(list(Path(summary["history"]).glob("*.json"))[0].name, "result-1.json")
        self.assertEqual(summary["comparison"]["decision"], "unavailable")
        self.analyse.assert_not_called()

    def test_transport_failure_does_not_reuse_the_partial_side(self):
        def provide(number, harness, suite):
            if number == 2:
                raise ab.run.RunError("Fixture transport failed.")
            return result(number, harness, suite)

        summary = self.collect(provide)
        self.assertEqual(summary["clean_pairs"], 2)
        self.assertEqual(len(self.measurements), 10)
        first, *accepted = summary["attempts"]
        self.assertEqual(first["status"], "incomplete")
        self.assertIn("Fixture transport failed", first["reasons"][0])
        self.assertEqual(first["sides"]["a"]["runs"][0]["id"], "result-1")
        self.assertEqual(accepted[0]["order"], ("b", "a"))
        self.assertNotIn(first["sides"]["a"]["round_id"], summary["selected_rounds"]["a"])

    def test_incompatible_clean_pair_is_retained_but_excluded(self):
        self.options.attempts = 2
        history = self.root / "explicit" / "history"
        self.options.history = history
        summary = self.collect(lambda number, harness, suite: result(number, harness, suite, memory="other" if number in (3, 4) else "balanced"))
        self.assertEqual(summary["stop_reason"], "attempts_exhausted")
        self.assertEqual(summary["clean_pairs"], 1)
        self.assertEqual(summary["attempts"][0]["status"], "rejected")
        self.assertIn("recorded settings", summary["attempts"][0]["reasons"][0])
        self.assertEqual(len(list(history.glob("*.json"))), 8)
        self.assertEqual(Path(summary["artifacts"]), history.resolve().parent / "artifacts")
        self.analyse.assert_not_called()

    def test_deadline_formats_and_past_deadline_do_not_schedule_work(self):
        self.assertEqual(ab.deadline("120"), 120)
        self.assertEqual(ab.deadline("1970-01-01T00:02:00Z"), 120)
        for invalid in ("NaN", "inf", "1970-01-01T00:02:00"):
            with self.subTest(invalid=invalid), self.assertRaises(argparse.ArgumentTypeError):
                ab.deadline(invalid)
        summary = self.collect(result, clock=lambda: self.options.until)
        self.assertEqual(summary["stop_reason"], "deadline")
        self.assertFalse(summary["attempts"])
        self.assertFalse(self.measurements)
        self.analyse.assert_not_called()


if __name__ == "__main__":
    unittest.main()
