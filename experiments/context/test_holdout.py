import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import holdout
from test_dev_tasks import REFERENCES


def make_bundle(bundle):
    for slug, reference in REFERENCES.items():
        task = bundle / slug
        task.mkdir(parents=True)
        (task / "main.py").write_text(reference, encoding="utf-8")


class HoldoutTests(unittest.TestCase):
    @unittest.skipUnless(Path("/usr/bin/sandbox-exec").is_file(), "macOS sandbox required")
    def test_reference_products_pass_all_held_out_cases_in_sandbox(self):
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "reference"
            make_bundle(bundle)
            result = holdout.score_bundle(bundle)
        self.assertEqual(result["bundle"], "reference")
        self.assertEqual(result["total"], 10)
        self.assertEqual(result["passed"], 10, result)
        self.assertEqual([(task["passed"], task["total"]) for task in result["tasks"].values()],
                         [(3, 3), (3, 3), (4, 4)])

    def test_refuses_symlink_products_without_reading_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outside = root / "unselected"
            outside.mkdir()
            (outside / "main.py").write_text("unselected", encoding="utf-8")
            bundle = root / "selected"
            bundle.mkdir()
            (bundle / "duplicate-files").symlink_to(outside, target_is_directory=True)
            task = bundle / "playwright-failures"
            task.mkdir()
            (task / "main.py").symlink_to(outside / "main.py")
            with patch.object(holdout, "inspect_program") as inspect:
                result = holdout.score_bundle(bundle)
            inspect.assert_not_called()
            alias = root / "alias"
            alias.symlink_to(bundle, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "bundle directory"):
                holdout.score_bundle(alias)
        self.assertEqual(result["passed"], 0)
        self.assertEqual(result["total"], 10)
        self.assertEqual({check["error"] for task in result["tasks"].values() for check in task["checks"]},
                         {"product unavailable"})

    def test_only_returns_sanitized_reasons_and_uses_generated_fixture_root(self):
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "selected"
            make_bundle(bundle)
            inspected_sources = []

            def inspect(work, script, argv, stdin, files):
                self.assertNotEqual(work, bundle)
                self.assertEqual(script.parent, work)
                self.assertTrue(all(work in path.parents for path in files))
                inspected_sources.append(script)
                return subprocess.CompletedProcess(argv, 0, "untrusted stdout", "untrusted stderr")

            with patch.object(holdout, "inspect_program", side_effect=inspect):
                result = holdout.score_bundle(bundle)
            self.assertEqual(len(inspected_sources), result["total"])
            self.assertEqual(len(set(inspected_sources)), 3)
        self.assertEqual(result["passed"], 0)
        self.assertEqual({check["error"] for task in result["tasks"].values() for check in task["checks"]},
                         {"unexpected stderr"})


if __name__ == "__main__":
    unittest.main()
