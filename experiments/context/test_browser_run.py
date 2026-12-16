from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import browser_run
import browser_workload
import endurance_run
import run


PATCHES = b'[["before", "after"]]'
PRODUCTS = {"browser-report": {"main.py": b"print('fixture')", "browser-patches.json": PATCHES}}
CHECK = {"name": "status_facet", "passed": True}


def measurement(first=150_000, passed=True):
    return {
        "id": "browser-fixture",
        "suite": "dev",
        "settings": {},
        "tasks": [{
            "id": "browser-report",
            "passed": passed,
            "checks": [{"name": "patch_protocol", "passed": passed, "error": ""}],
            "metrics": {"turns": int(bool(first))},
            "context_metrics": {"input_by_turn": [first, 42] if first else []},
        }],
    }


class BrowserRunTests(unittest.TestCase):
    def test_evaluate_accepts_verified_complete_artifacts_and_records_first_turn(self):
        result = measurement()
        verify = Mock(return_value=[CHECK])
        self.assertEqual(browser_run.evaluate(result, PRODUCTS, 17, verify), 150_000)
        verify.assert_called_once_with(PATCHES.decode(), 17)
        task = result["tasks"][0]
        self.assertTrue(result["browser_verified"])
        self.assertTrue(task["passed"])
        self.assertEqual(task["checks"][-1], CHECK | {"error": ""})
        self.assertEqual(task["metrics"]["first_input_tokens"], 150_000)

    def test_evaluate_rejects_missing_artifacts_or_failed_benchmark(self):
        for files, passed in (({}, True), ({"main.py": b"fixture"}, True),
                              ({"browser-patches.json": PATCHES}, True), (PRODUCTS["browser-report"], False)):
            with self.subTest(files=files.keys(), passed=passed):
                result = measurement(passed=passed)
                verify = Mock()
                browser_run.evaluate(result, {"browser-report": files}, 17, verify)
                verify.assert_not_called()
                self.assertFalse(result["browser_verified"])
                self.assertFalse(result["tasks"][0]["passed"])
                self.assertEqual(result["tasks"][0]["checks"][-1], {
                    "name": "browser-verification", "passed": False, "error": "Browser check failed.",
                })

    def test_evaluate_rejects_missing_or_failed_checks(self):
        for checks, failure, completed in (([], None, False), (None, ValueError("bad patches"), False),
                                            ([CHECK | {"passed": False}], None, True)):
            with self.subTest(checks=checks, failure=failure), redirect_stderr(StringIO()):
                result = measurement()
                browser_run.evaluate(result, PRODUCTS, 17, Mock(return_value=checks, side_effect=failure))
                self.assertEqual(result["browser_verified"], completed)
                self.assertFalse(result["tasks"][0]["passed"])
                self.assertFalse(result["tasks"][0]["checks"][-1]["passed"])

    def test_finish_saves_result_artifacts_and_context_qualification(self):
        for first, expected in ((0, 1), (99_999, 1), (100_000, 0), (300_000, 0), (300_001, 1)):
            with self.subTest(first=first), tempfile.TemporaryDirectory() as temp, redirect_stdout(StringIO()):
                result = measurement(first=first)
                output = Path(temp)
                with patch.object(run, "_execute") as execute:
                    code = browser_run.finish(result, PRODUCTS, 17, "workload fixture", Mock(return_value=[CHECK]), output)
                self.assertEqual(code, expected)
                destination = output / ("history" if first else "failed")
                saved = json.loads((destination / "browser-fixture.json").read_text())
                self.assertEqual(saved["context_target_met"], expected == 0)
                self.assertEqual(saved["settings"]["workload_sha256"], sha256(b"workload fixture").hexdigest())
                self.assertEqual(saved["tasks"][0]["artifacts"], sorted(PRODUCTS["browser-report"]))
                self.assertEqual(saved["tasks"][0]["main_py_sha256"],
                                 sha256(PRODUCTS["browser-report"]["main.py"]).hexdigest())
                self.assertEqual((output / "artifacts/browser-fixture/browser-report/browser-patches.json").read_bytes(), PATCHES)
                self.assertEqual(execute.call_count, int(bool(first)))
                if first:
                    self.assertEqual(execute.call_args.args[0][-2:], ["--output", str(output / "report.html")])

    def test_finish_does_not_award_credit_for_unverified_artifacts(self):
        with tempfile.TemporaryDirectory() as temp, redirect_stdout(StringIO()), patch.object(run, "_execute"):
            result = measurement()
            output = Path(temp)
            self.assertEqual(browser_run.finish(result, {}, 17, "fixture", Mock(), output), 1)
            saved = json.loads((output / "history/browser-fixture.json").read_text())
            self.assertTrue(saved["context_target_met"])
            self.assertFalse(saved["browser_verified"])
            self.assertFalse(saved["tasks"][0]["passed"])
            self.assertFalse((output / "artifacts").exists())

    def test_validate_browser_artifact_bundle_and_patch_protocol(self):
        descriptor = {"browser-report": {"artifacts": tuple(PRODUCTS["browser-report"]), "writable": ("main.py",)}}
        with tempfile.TemporaryDirectory() as temp, patch.object(run, "_suite_tasks", return_value=descriptor):
            path = Path(temp) / "artifacts.json"
            result = measurement()
            files = {name: data.decode() for name, data in PRODUCTS["browser-report"].items()}
            path.write_text(json.dumps({"id": result["id"], "tasks": {"browser-report": files}}))
            self.assertEqual(run._read_artifacts(path, result), PRODUCTS)
            files["browser-patches.json"] = "{}"
            path.write_text(json.dumps({"id": result["id"], "tasks": {"browser-report": files}}))
            with self.assertRaisesRegex(run.RunError, "browser patches"):
                run._read_artifacts(path, result)
        self.assertEqual(browser_workload._validate_patches(PATCHES.decode(), "before"), "after")
        for encoded in ('[["before", 8]]', '[["missing", "after"]]', '[["before", "__REPORT_DATA__"]]'):
            with self.subTest(encoded=encoded), self.assertRaises(ValueError):
                browser_workload._validate_patches(encoded, "before")

    def test_isolated_driver_uses_staged_workload_and_measurement(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp)
            root = endurance_run.stage(project, 17, "working-v2")
            self.assertTrue((project / "working-v2.mjs").is_file())
            self.assertTrue((project / "working-context.mjs").is_file())
            source = "TASKS = {'browser-report': {'version': '1.seed17'}}\n"
            (root / "dev_tasks.py").write_text(source)
            (root / "browser_workload.py").write_text(
                f"def verify_patches(raw, seed):\n"
                f"    assert raw == {PATCHES.decode()!r} and seed == 17\n"
                f"    return {[CHECK]!r}\n"
            )
            with (root / "run.py").open("a") as staged:
                staged.write(
                    "\ndef measure(tunnel, harness, suite, effort):\n"
                    "    from dev_tasks import TASKS\n"
                    "    assert TASKS['browser-report']['version'] == '1.seed17'\n"
                    "    assert (tunnel, harness, suite, effort) == ('devbox', 'working-v2', 'dev', 'high')\n"
                    f"    return {measurement()!r}, {PRODUCTS!r}\n"
                    "\ndef _execute(*args, **kwargs):\n    pass\n"
                )
            output = project / "output"
            completed = subprocess.run(
                [sys.executable, "-IB", "-c", browser_run.DRIVER, str(run.ROOT),
                 "devbox", "working-v2", "high", "17", str(output)],
                cwd=root, text=True, capture_output=True, timeout=10,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            stored = json.loads((output / "history/browser-fixture.json").read_text())
            self.assertEqual(stored["settings"]["workload_sha256"], sha256(source.encode()).hexdigest())
            self.assertTrue(stored["browser_verified"])
