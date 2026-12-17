from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import endurance_run


class EnduranceRunTests(unittest.TestCase):
    def test_cli_stages_seeded_copies_and_harness_dependencies_privately(self):
        for harness in ("classic", "state", "guided", "working", "working-v2"):
            with self.subTest(harness=harness):
                workspace = []

                def inspect_command(arguments, *, cwd):
                    project = cwd.parents[1]
                    workspace.append(project)
                    self.assertEqual(stat.S_IMODE(project.stat().st_mode), 0o700)
                    self.assertEqual(cwd, project / "experiments" / "context")
                    self.assertEqual(arguments[:3], [sys.executable, "-IB", "-c"])
                    self.assertEqual(arguments[-4:], ["devbox", harness, "high", str(endurance_run.OUTPUT)])
                    for name in endurance_run.ENGINE_FILES:
                        self.assertEqual(
                            (cwd / name).read_bytes(), (endurance_run.ROOT / name).read_bytes(),
                        )
                    seeded = runpy.run_path(str(cwd / "dev_tasks.py"))
                    self.assertEqual(seeded["TASKS"]["rounds-audit"]["version"], "1.seed7")
                    for name in endurance_run.STATE_FILES:
                        actual = project / name
                        if harness in ("classic", "working", "working-v2"):
                            self.assertFalse(actual.exists())
                        else:
                            self.assertEqual(actual.read_bytes(), (endurance_run.PROJECT / name).read_bytes())
                    self.assertEqual((cwd / "guided.ts").is_file(), harness == "guided")
                    projection = project / endurance_run.WORKING_CONTEXT
                    self.assertEqual((project / "working-v2.mjs").exists(), harness == "working-v2")
                    if harness in ("working", "working-v2"):
                        self.assertEqual(projection.read_bytes(),
                                         (endurance_run.PROJECT / endurance_run.WORKING_CONTEXT).read_bytes())
                    else:
                        self.assertFalse(projection.exists())
                    return subprocess.CompletedProcess(arguments, 0)

                arguments = ["endurance_run.py", "--tunnel", "devbox", "--harness", harness,
                             "--seed", "7", "--effort", "high"]
                with (
                    patch.object(sys, "argv", arguments),
                    patch.object(endurance_run.subprocess, "run", side_effect=inspect_command) as command,
                ):
                    self.assertEqual(endurance_run.main(), 0)
                command.assert_called_once()
                self.assertFalse(workspace[0].exists())

    def test_seed_validation_precedes_staging(self):
        for seed in ("-1", "100"):
            with (
                self.subTest(seed=seed),
                patch.object(sys, "argv", ["endurance_run.py", "--tunnel", "devbox", "--seed", seed]),
                patch.object(endurance_run, "stage") as stage,
                redirect_stderr(StringIO()),
                self.assertRaises(SystemExit) as failure,
            ):
                endurance_run.main()
            stage.assert_not_called()
            self.assertEqual(failure.exception.code, 2)

    def test_driver_reuses_runner_and_only_writes_endurance_destinations(self):
        for turns in (0, 1):
            with self.subTest(turns=turns), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / ".state" / "endurance"
                result = {"id": "sample", "suite": "dev", "tasks": [{"metrics": {"turns": turns}}]}
                products = {"rounds-audit": {"main.py": b"print('example')"}}
                runner = SimpleNamespace(
                    IDENTIFIER=re.compile(r"[a-z]+"),
                    RunError=RuntimeError,
                    measure_profile=Mock(return_value=(result, products)),
                    _save_result=Mock(return_value=Path("sample.json")),
                )
                series = SimpleNamespace(classify=Mock(return_value="clean"))
                arguments = ["-c", "devbox", "guided", "high", str(output)]
                with (
                    patch.dict(sys.modules, {"run": runner, "series": series}),
                    patch.object(sys, "argv", arguments),
                    patch.object(sys, "path", sys.path.copy()),
                    redirect_stdout(StringIO()) as printed,
                ):
                    if turns:
                        exec(endurance_run.DRIVER, {})
                    else:
                        with self.assertRaisesRegex(SystemExit, "No model responses"):
                            exec(endurance_run.DRIVER, {})
                runner.measure_profile.assert_called_once_with("devbox", "guided", "dev", "high")
                if turns:
                    runner._save_result.assert_called_once_with(
                        result, output / "history", output / "report.html", products,
                    )
                    self.assertIn("sample.json (clean)", printed.getvalue())
                else:
                    runner._save_result.assert_called_once_with(result, output / "failed")
                    series.classify.assert_not_called()
                self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
