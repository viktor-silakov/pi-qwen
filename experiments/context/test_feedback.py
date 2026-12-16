"""Exercise artifact transfer, measured feedback and the seeded browser bug."""

import ast
import json
import os
import subprocess
import unittest
from unittest.mock import patch

from experiments.context import feedback


class BrowserFeedbackTests(unittest.TestCase):
    def load_task(self, source):
        scope = {}
        exec(compile(source, "<generated browser feedback>", "exec"), scope)
        self.assertEqual(set(scope["TASKS"]), {"browser-report"})
        task = scope["TASKS"]["browser-report"]
        self.assertEqual(task["writable"], ("main.py",))
        self.assertEqual(task["artifacts"], ("main.py", "browser-patches.json"))
        self.assertIn("PAGE =", task["files"]["experiments/context/report.py"])
        return task

    def test_repair_restores_main_and_sends_only_failed_scenarios(self):
        original = '# restored source\nraise RuntimeError("do not execute")\n'
        checks = [
            {"name": "empty_history", "passed": True},
            {"name": "history_and_task_links", "passed": False, "error": "untrusted page text"},
            {"name": "report_template_patches", "passed": True},
        ]
        task = self.load_task(feedback.repair_source(73, original, checks))
        self.assertEqual(task["version"], "feedback-repair2.seed73")
        self.assertEqual(task["files"]["main.py"], original)
        self.assertEqual(task["followups"], ())
        self.assertIn("history_and_task_links", task["prompt"])
        self.assertIn("When Back returns to the initial URL", task["prompt"])
        self.assertIn("Apply the period after the status filter.", task["prompt"])
        self.assertIn("Сбросить фильтры", task["prompt"])
        self.assertNotIn("empty_history", task["prompt"])
        self.assertNotIn("untrusted page text", task["prompt"])

    def test_repair_requires_a_measured_browser_failure(self):
        with self.assertRaises(ValueError):
            feedback.repair_source(0, "print('[]')", [{"name": "empty_history", "passed": True}])
        with self.assertRaises(ValueError):
            feedback.repair_source(0, "print('[]')", [{"name": "browser-verification", "passed": False}])

    def check_initial(self, task):
        self.assertEqual(task["version"], "feedback-bug2.seed9")
        self.assertEqual(len(task["followups"]), 2)
        self.assertIn("check_patch.py", task["files"])
        self.assertIn("targeted searches", task["prompt"])
        self.assertIn("Playwright reported", task["prompt"])
        self.assertIn("history_and_task_links", task["prompt"])
        self.assertNotIn("===== experiments/context/", task["prompt"])
        main = ast.parse(task["files"]["main.py"])
        emitted = ast.literal_eval(main.body[1].value)
        self.assertEqual(emitted, [list(pair) for pair in feedback._seeded_patches()])
        calls = []

        def run(argv, stdin):
            calls.append((argv, stdin))
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(emitted), stderr="")

        self.assertTrue(task["check"](run)[0]["passed"])
        self.assertEqual(calls, [([], "")])

    def test_initial_generation_is_gated_on_browser_reproduction(self):
        with patch.object(feedback.workload, "verify_patches", return_value=[
            {"name": "history_and_task_links", "passed": False},
            {"name": "empty_history", "passed": True},
        ]) as verify:
            self.check_initial(self.load_task(feedback.initial_source(9)))
        payload, seed = verify.call_args.args
        self.assertEqual(seed, 9)
        self.assertEqual(json.loads(payload), [list(pair) for pair in feedback._seeded_patches()])

        for result in ([], [{"name": "history_and_task_links", "passed": True}]):
            with patch.object(feedback.workload, "verify_patches", return_value=result):
                with self.assertRaises(RuntimeError):
                    feedback.initial_source(9)

    @unittest.skipUnless(os.environ.get("PI_QWEN_BROWSER_SMOKE") == "1",
                         "requires Playwright and Chromium")
    def test_real_playwright_generates_initial_feedback(self):
        self.check_initial(self.load_task(feedback.initial_source(9)))
