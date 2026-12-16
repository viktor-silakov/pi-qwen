"""Tests for the browser task protocol and the actual headless smoke path."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from experiments.context import browser_workload as workload


class BrowserWorkloadTests(unittest.TestCase):
    def test_generated_task_is_self_contained(self):
        scope = {}
        exec(compile(workload.task_source(17), "<generated dev tasks>", "exec"), scope)
        task = scope["TASKS"]["browser-report"]
        self.assertEqual(task["version"], "2.seed17")
        self.assertIn("initial URL without a fragment", task["followups"][-1])
        self.assertEqual(task["writable"], ("main.py",))
        self.assertEqual(len(task["followups"]), 2)
        self.assertGreater(len(task["prompt"].encode()), 500_000)
        self.assertEqual(task["prompt"].count("===== experiments/context/report.py ====="), 1)
        self.assertIn("__REPORT_DATA__", task["files"][workload.REPORT_PATH])

        payload = json.dumps([["id=\"history-count\"", 'id="history-count" aria-live="polite"']])
        calls = []

        def run(argv, stdin):
            calls.append((argv, stdin))
            return subprocess.CompletedProcess(argv, 0, stdout=payload, stderr="")

        self.assertEqual(task["check"](run), [
            {"name": "report_template_patches", "passed": True, "error": ""},
        ])
        self.assertEqual(calls, [([], "")])

    def test_rejects_no_edits_and_bad_anchors(self):
        examples = [
            "[]", "{}", "null", "invalid", '[[1, "x"]]', '[["", "x"]]',
            '[["missing", "x"]]', '[["<div", "x"]]', '[["__REPORT_DATA__", "x"]]',
            json.dumps([["id=\"history-count\"", "x" * workload.LIMIT]]),
        ]
        for encoded in examples:
            with self.subTest(encoded=encoded[:80]):
                def run(argv, stdin):
                    return subprocess.CompletedProcess(argv, 0, stdout=encoded, stderr="")
                self.assertFalse(workload.check(run)[0]["passed"])

    def test_source_and_standalone_render_use_same_anchors(self):
        anchor = 'id="history-count"'
        replacement = f'{anchor} aria-live="polite"'
        patch = json.dumps([[anchor, replacement]])
        blank = workload.report.build_report([], [])
        self.assertIn(replacement, workload._validate_patches(patch, blank))
        self.assertIn(replacement, workload._validate_patches(patch, workload.report.PAGE))

    @unittest.skipUnless(os.environ.get("PI_QWEN_BROWSER_SMOKE") == "1",
                         "requires Playwright and Chromium")
    def test_real_headless_rejects_missing_features(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # verify() consumes the artifact without launching this source.
            (root / "main.py").write_text("raise RuntimeError('model source executed')", encoding="utf-8")
            (root / workload.PATCH_FILE).write_text("[]", encoding="utf-8")
            results = workload.verify(root, 17)
        self.assertEqual([item["name"] for item in results if item["passed"]],
                         ["unknown_fragment_keeps_default", "empty_history"])
        self.assertEqual(len(results), 7)
