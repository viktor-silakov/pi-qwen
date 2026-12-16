"""Verify trusted starter and reference fixtures without running the benchmark."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import maintenance


REPORT_FIX = '''    if type(value) not in (int, float) or value < 0:
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None
'''


SAMPLING_REFACTOR = '''RULES = {
    "temperature": (lambda value: value <= 2, "temperature must be between 0 and 2"),
    "top_p": (lambda value: 0 < value <= 1, "top_p must be greater than 0 and at most 1"),
    "top_k": (lambda value: type(value) is int, "top_k must be an integer"),
    "seed": (lambda value: type(value) is int, "seed must be an integer"),
    "repetition_penalty": (lambda value: value > 0, "repetition_penalty must be positive"),
}


def validate_sampling(sampling):
    for name, value in sampling.items():
        if name not in RULES:
            raise ValueError(f"unsupported sampling option: {name}")
        if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
            raise ValueError(f"invalid {name}")
        accept, message = RULES[name]
        if not accept(value):
            raise ValueError(message)
'''


def reference(name, source):
    if name == "report-number-overflow":
        before, _, tail = source.partition("    if type(value)")
        _, after = tail.split("\n\ndef main():", 1)
        return before + REPORT_FIX + "\n\ndef main():" + after
    before, _, tail = source.partition("def validate_sampling")
    _, after = tail.split("\n\ndef main():", 1)
    return before + SAMPLING_REFACTOR + "\n\ndef main():" + after


class MaintenanceTests(unittest.TestCase):
    def run_checks(self, task, source):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in task["files"].items():
                (root / name).write_text(text, encoding="utf-8")
            (root / "main.py").write_text(source, encoding="utf-8")

            def run(argv, stdin):
                return subprocess.run(
                    [sys.executable, "-IB", "main.py", *argv], cwd=root,
                    input=stdin, text=True, capture_output=True, timeout=5,
                )

            checks = task["check"](run)
            visible = subprocess.run(
                [sys.executable, "-B", "-m", "unittest", "-q", "test_acceptance"],
                cwd=root, text=True, capture_output=True, timeout=10,
            )
        return checks, visible

    def test_reference_and_starter(self):
        for seed in (0, 27):
            tasks = maintenance.tasks_for_seed(seed)
            self.assertEqual(set(tasks), {"report-number-overflow", "sampling-validation-refactor"})
            for name, task in tasks.items():
                with self.subTest(seed=seed, task=name):
                    self.assertEqual(task["version"], f"1.seed{seed}")
                    self.assertEqual(len(task["followups"]), 2)
                    self.assertEqual(task["writable"], ["main.py"])
                    self.assertEqual(task["artifacts"], ["main.py"])
                    start = task["files"]["main.py"]
                    checks, visible = self.run_checks(task, start)
                    failures = {check["name"] for check in checks if not check["passed"]}
                    if name == "report-number-overflow":
                        self.assertEqual(failures, {"overflow", "exact_integers"})
                        self.assertEqual(visible.returncode, 1)
                    else:
                        self.assertEqual(failures, set())
                        self.assertEqual(visible.returncode, 0, visible.stderr)
                        check_source = task["check_source"]
                        self.assertFalse(check_source(start)[0]["passed"])
                        self.assertFalse(check_source("invalid ( syntax")[0]["passed"])
                        self.assertFalse(check_source(SAMPLING_REFACTOR.split("def validate_sampling")[0] + start)[0]["passed"])
                    fixed = reference(name, start)
                    checks, visible = self.run_checks(task, fixed)
                    self.assertTrue(all(check["passed"] for check in checks), checks)
                    self.assertEqual(visible.returncode, 0, visible.stderr)
                    if "check_source" in task:
                        self.assertTrue(all(check["passed"] for check in task["check_source"](fixed)))

    def test_descriptor_can_be_staged_as_dev_tasks(self):
        folder = Path(maintenance.__file__).parent
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(folder / "tasks.py", root / "tasks.py")
            source = (folder / "maintenance.py").read_text(encoding="utf-8")
            (root / "dev_tasks.py").write_text(source + "\nTASKS = tasks_for_seed(0)\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-IB", "-c",
                 "import sys; sys.path.insert(0, '.'); from dev_tasks import TASKS; assert len(TASKS) == 2"],
                cwd=root, text=True, capture_output=True, timeout=5,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
