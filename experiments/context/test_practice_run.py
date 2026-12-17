from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import practice_run as practice
from quality import measure_quality


def row(passed, tokens=100):
    return {"id": "browser-report", "passed": passed, "main_py_sha256": sha256(b"code").hexdigest(),
            "checks": [{"name": "history_and_task_links", "passed": passed}],
            "metrics": dict.fromkeys(["seconds", "input", "output", "cache_read", "cache_write",
                                       "tool_calls", "tool_errors", "turns", "refusals", "errors", "timeouts"], 1)
                       | {"total_tokens": tokens, "max_input_tokens": tokens}}


class PracticeTests(unittest.TestCase):
    def test_cli_defaults_to_adaptive_auto(self):
        argv = ["practice_run.py", "--tunnel", "devbox", "--suite", "maintenance"]
        with patch.object(sys, "argv", argv), patch.object(practice, "execute", return_value=0) as execute, \
                patch("quality_report.main"):
            self.assertEqual(practice.main(), 0)
        args, _, label = execute.call_args.args
        self.assertEqual((args.harness, label), ("adaptive-auto", "adaptive-auto"))

    def test_driver_selects_the_projection_and_auto_check_independently(self):
        for requested, actual, auto in (("classic", "classic", False), ("auto", "classic", True),
                                        ("adaptive", "adaptive", False), ("adaptive-auto", "adaptive", True)):
            with self.subTest(requested=requested):
                measure = Mock(return_value=({}, {}))
                save = Mock()
                argv = ["-c", "local-source", "devbox", requested, "low", "4", "output",
                        "maintenance", "1", requested, "group", "120"]
                with patch.dict(sys.modules, {"run": SimpleNamespace(measure=measure),
                                               "practice_run": SimpleNamespace(AUTO_PROFILES=practice.AUTO_PROFILES, save_attempt=save)}), \
                        patch.object(sys, "argv", argv), patch.object(sys, "path", sys.path[:]), \
                        patch.object(Path, "read_bytes", return_value=b"source"):
                    exec(practice.DRIVER, {})
                measure.assert_called_once_with("devbox", actual, "dev", "low", auto_check=auto, pi_timeout=120)
                save.assert_called_once()

    def test_maintenance_keeps_a_single_check_and_never_hides_a_prior_failure(self):
        task = row(False)
        task["checks"] = [{"name": "shape", "passed": False, "error": "initial failure"}]
        items = {"browser-report": {"check_source": lambda source: [
            {"name": "shape", "passed": True, "error": ""},
            {"name": "syntax", "passed": True, "error": ""},
        ]}}
        practice.revalidate_maintenance({"tasks": [task]}, {}, items)
        self.assertEqual([check["name"] for check in task["checks"]], ["shape", "syntax"])
        self.assertFalse(task["checks"][0]["passed"])
        self.assertFalse(task["passed"])

    def test_quality_tracks_real_memory_and_separates_budget_from_correctness(self):
        task = row(True)
        task["host"] = {"samples": 3, "gateway_completions": task["metrics"]["turns"],
                        "memory_pressure_peak": 1}
        task["metrics"].update(auto_checks=2, auto_stops=1)
        attempt = {"settings": {"memory": "26G", "initial_server_paused": False},
                   "context": 1_048_576, "host_preflight": {"status": "ready"}, "tasks": [task]}
        summary = {"suite": "maintenance", "elapsed_seconds": 299}
        measure_quality(summary, [attempt])
        self.assertEqual((summary["memory"], summary["accepted"], summary["clean"]), ("26G", 1, True))
        self.assertEqual((summary["auto_checks"], summary["auto_stops"]), (2, 1))
        other = dict(attempt, settings=dict(attempt["settings"], memory="30G"))
        summary["elapsed_seconds"] = 301
        measure_quality(summary, [attempt, other])
        self.assertEqual(summary["attempt_memory"], ["26G", "30G"])
        self.assertIsNone(summary["memory"])
        self.assertFalse(summary["clean"])
        self.assertEqual(summary["accepted"], 0)

    def test_feedback_with_prior_auto_success_still_requires_all_final_browser_checks(self):
        from bridge import EXPECTED_CHECKS

        checks = [{"name": name, "passed": name != "history_and_task_links"}
                  for name in EXPECTED_CHECKS]
        products = {"browser-report": {"main.py": b"code", "browser-patches.json": b"[]"}}
        task = row(True)
        task["checks"] = [{"name": "template", "passed": True}]
        task["metrics"]["auto_stops"] = 1
        result = {"tasks": [task]}
        with patch("browser_workload.verify_patches", return_value=checks) as verifier:
            practice.revalidate_feedback(result, products, 73)
            verifier.assert_called_once_with("[]", 73)
        self.assertTrue(result["browser_verified"])
        self.assertFalse(task["passed"])
        self.assertIn("history_and_task_links", [c["name"] for c in task["checks"] if not c["passed"]])

    def test_stage_copies_adaptive_and_bridge_and_sets_a_real_benchmark_timeout(self):
        profiles = [("auto", "maintenance", "120"), ("adaptive", "endurance", "600"),
                    ("adaptive-auto", "maintenance", "120"), ("adaptive-auto", "feedback", "600"),
                    ("adaptive-auto", "endurance", "600")]
        for harness, suite, timeout in profiles:
            with self.subTest(harness=harness), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                args = SimpleNamespace(harness=harness, seed=4, tunnel="devbox", suite=suite, effort="low")

                def simulate(cmd, cwd, check):
                    self.assertEqual(cmd[-1], timeout)
                    self.assertEqual(cmd[-9], harness)
                    self.assertTrue((cwd / "bridge.py").is_file())
                    for name in ("adaptive-context.mjs", "working-context.mjs"):
                        module = cwd.parents[1] / name
                        if harness.startswith("adaptive"):
                            self.assertEqual(module.read_bytes(), (practice.run.PROJECT / name).read_bytes())
                        else:
                            self.assertFalse(module.exists())
                    stored = folder / "measurement.json"
                    stored.write_text(json.dumps({"tasks": [row(True)], "id": "example"}))
                    (cwd / "receipt").write_text(str(stored))

                with patch.object(practice, "source_for", return_value="original"), \
                        patch.object(practice.subprocess, "run", side_effect=simulate), redirect_stdout(StringIO()):
                    self.assertEqual(practice.execute(args, folder, harness), 0)

    def test_combined_summary_preserves_both_counter_pairs(self):
        task = row(True)
        task["metrics"].update(auto_checks=3, auto_stops=1, projection_calls=7, projection_changes=2)
        totals = practice.summarize([{"id": "first", "tasks": [task]}])["metrics"]
        self.assertEqual([totals[key] for key in ("auto_checks", "auto_stops",
                                                 "projection_calls", "projection_changes")], [3, 1, 7, 2])

    def test_source_check_is_required(self):
        task = row(True)
        task["id"] = "refactor"
        result = {"tasks": [task], "settings": {}}
        check = Mock(return_value=[{"name": "shape", "passed": False, "error": "Missing refactor."}])
        tasks = SimpleNamespace(TASKS={"refactor": {"check_source": check}})
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {"dev_tasks": tasks}), \
                patch.object(practice.run, "_save_result", return_value=Path(tmp)/"measurement"), \
                patch.object(Path, "cwd", return_value=Path(tmp)), redirect_stdout(StringIO()):
            practice.save_attempt(result, {}, 3, Path(tmp), "maintenance", 1, "classic", "group", b"source")
        check.assert_called_once_with("")
        self.assertFalse(task["passed"])

    def test_feedback_retries_once_and_charges_both_attempts(self):
        for first, verified, last in [(False, True, True), (False, True, False),
                                      (False, False, False), (True, True, True)]:
            with self.subTest(first=first, verified=verified, last=last), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                args = SimpleNamespace(harness="classic", seed=4, tunnel="devbox", suite="feedback", effort="low")
                calls = []

                def simulate(cmd, cwd, check):
                    index = len(calls)
                    calls.append((cwd/"dev_tasks.py").read_text())
                    item = row(last if index else first, 150 if index else 100)
                    result = {"tasks": [item], "browser_verified": verified, "id": str(index)}
                    artifact = folder/"artifacts"/str(index)/"browser-report"
                    artifact.mkdir(parents=True)
                    (artifact/"main.py").write_bytes(b"code")
                    stored = folder/f"{index}.json"
                    stored.write_text(json.dumps(result))
                    (cwd/"receipt").write_text(str(stored))

                with patch.object(practice, "source_for", return_value="original"), \
                        patch("feedback.repair_source", return_value="repair"), \
                        patch.object(practice.subprocess, "run", side_effect=simulate), redirect_stdout(StringIO()):
                    status = practice.execute(args, folder, "classic")
                summary = json.loads(next((folder/"groups").glob("*.json")).read_text())
                retry = verified and not first
                self.assertEqual(calls, ["original", "repair"] if retry else ["original"])
                self.assertEqual(status, int(not last))
                self.assertEqual(summary["metrics"]["total_tokens"], 250 if retry else 100)
                self.assertEqual(summary["metrics"]["max_input_tokens"], 150 if retry else 100)
                self.assertEqual(summary["first_pass"], first)
