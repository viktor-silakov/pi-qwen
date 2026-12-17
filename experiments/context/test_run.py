import json
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import os
import re
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest.mock import patch

import run


def benchmark_result(harness="classic", suite="smoke", effort="low"):
    return {
        "id": "20261216T120000Z-1234abcd",
        "timestamp": "2026-12-16T12:00:00+00:00",
        "model": "qwen4:35b-a3b-nvfp4",
        "fork": "local/qwen4",
        "harness": harness,
        "suite": suite,
        "context": run.CONTEXT,
        "settings": {
            "effort": effort,
            "max_tokens": 16384,
            "memory": "balanced",
            "pi_version": "0.73.0",
            "no_session": True,
            "cache_policy": "server defaults; no cache reset",
            "seconds": "wall clock for the Pi process; excludes checks and preflight",
        },
        "tasks": [
            {
                "id": slug,
                "version": task["version"],
                "passed": False,
                "checks": [{"name": "example", "passed": False, "error": "Program failed validation."}],
                "metrics": {metric: 1 for metric in run.METRICS} | {"seconds": 2.1},
                "tools": {"write": 1, **({"step_state": 1} if harness in ("state", "guided") else {})},
                "error": "",
            }
            for slug, task in run._suite_tasks(suite).items()
        ],
    }


def preflight_result():
    return {"status": "ready", "samples": 2, "seconds": 2.0, "cpu_pct": 12.0, "gpu_pct": 3, "memory_pressure": 1}


def measured_result(harness="classic", suite="smoke", effort="low"):
    result = benchmark_result(harness, suite, effort)
    result["settings"].update(run.HOST_PREFLIGHT_SETTINGS)
    result["host_preflight"] = preflight_result()
    return result


class RunTests(unittest.TestCase):
    def test_working_requires_projection_evidence_on_every_task(self):
        for harness in ("working", "working-v2"):
            with self.subTest(harness=harness):
                self.check_projection_evidence(harness)

    def check_projection_evidence(self, harness):
        data = benchmark_result(harness)
        recorded = {"projection_calls": 1, "projection_changes": 0}
        for task in data["tasks"]:
            task["metrics"].update(recorded)
        self.assertEqual(run.validate_result(data, harness), data)
        metrics = data["tasks"][-1]["metrics"]
        for changes in (
            {"projection_calls": 0}, {"projection_changes": 2}, {"turns": 2}, {"projection_calls": True},
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(run.RunError, "projection counters|metric count"):
                data["tasks"][-1]["metrics"] = metrics | changes
                run.validate_result(data, harness)
        for key in recorded:
            with self.subTest(missing=key), self.assertRaisesRegex(run.RunError, "projection counters"):
                data["tasks"][-1]["metrics"] = {field: value for field, value in metrics.items() if field != key}
                run.validate_result(data, harness)

    def test_working_transport_uploads_projection_modules(self):
        for harness in ("working", "working-v2"):
            with self.subTest(harness=harness):
                self.check_working_transport(harness)

    def check_working_transport(self, harness):
        data = benchmark_result(harness)
        for task in data["tasks"]:
            task["metrics"].update(projection_calls=1, projection_changes=0)
        calls = []

        def execute(arguments, operation, **options):
            calls.append(arguments)
            if operation == "Downloading benchmark result":
                Path(arguments[-1]).write_text(json.dumps(data), encoding="utf-8")
            if operation == "Downloading host preflight result":
                Path(arguments[-1]).write_text(json.dumps(preflight_result()), encoding="utf-8")

        with tempfile.TemporaryDirectory() as directory, patch.object(run, "PROJECT", Path(directory)):
            with patch.object(run, "_execute") as remote, self.assertRaisesRegex(run.RunError, "extension is missing"):
                run.measure("devbox", harness, "smoke")
            remote.assert_not_called()
            module = Path(directory) / run.WORKING_CONTEXT
            module.write_text("export const projectWorking = messages => messages;\n", encoding="utf-8")
            module_name = run.WORKING_CONTEXT
            if harness == "working-v2":
                module_name = "working-v2.mjs"
                (Path(directory) / module_name).touch()
            with patch.object(run, "_execute", side_effect=execute):
                result, products = run.measure("devbox", harness, "smoke")
        self.assertEqual(result["tasks"], data["tasks"])
        self.assertEqual(products, {})
        uploads = [call for call in calls if call[1] == "cp" and ":" in call[-1]]
        self.assertEqual({Path(call[2]).name for call in uploads}, {"bench.py", "tasks.py", run.WORKING_CONTEXT, module_name})
        self.assertIn(str(module), [call[2] for call in uploads])
        command = next(call[-1] for call in calls if "--output result.json" in call[-1])
        self.assertIn(f"--working-context {module_name}", command)
        self.assertNotIn("--extension", command)
        self.assertNotIn("--guidance", command)

    def test_context_metrics_keep_exact_numeric_schema(self):
        data = benchmark_result()
        expected = {"input_by_turn": [1, 4], **{key: 8 for key in run.CONTEXT_METRICS}}
        data["tasks"][0]["context_metrics"] = dict(expected, raw_response="private")
        self.assertEqual(run.validate_result(data, "classic")["tasks"][0]["context_metrics"], expected)
        invalid = (("input_by_turn", "1,4"), ("input_by_turn", [True]), ("input_by_turn", [-1]),
                   ("replay_input_tokens", -1), ("peak_input_tokens", 3.5), ("unchanged_reads", True))
        for field, value in invalid:
            data["tasks"][0]["context_metrics"] = expected | {field: value}
            with self.subTest(field=field, value=value), self.assertRaisesRegex(run.RunError, "context"):
                run.validate_result(data, "classic")

    def test_preflight_validation_rejects_non_numeric_and_unknown_values(self):
        expected = preflight_result()
        data = benchmark_result() | {"host_preflight": dict(expected, processes=["private"])}
        self.assertEqual(run.validate_result(data, "classic")["host_preflight"], expected)
        for field, value in (("cpu_pct", 101), ("seconds", float("inf")), ("samples", False),
                             ("memory_pressure", 3), ("status", "private status")):
            data["host_preflight"] = expected | {field: value}
            with self.subTest(field=field), self.assertRaisesRegex(run.RunError, "host preflight"):
                run.validate_result(data, "classic")

    def test_preflight_waits_until_ready_or_budget_is_exhausted(self):
        for status, readings in (
            ("ready", [(81, 50, 1), (80, 50, 1)]),
            ("ready", [(80, 50, 2), (80, 50, 1)]),
            ("busy", [(20, 51, 1)] * 8),
            ("unavailable", [(40, None, 1)]),
        ):
            with self.subTest(status=status, readings=readings):
                clock = [100.0]
                values = iter([(0, 0, 1), *readings])
                def read_sample():
                    cpu, gpu, pressure = next(values)
                    return cpu, None, None, pressure, gpu

                bench = SimpleNamespace(read_host_sample=read_sample,
                                        summarize_host=lambda samples: {"cpu_avg_pct": samples[-1][0]})
                fake_time = SimpleNamespace(monotonic=lambda: clock[0],
                                            sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds))
                output = StringIO()
                with (
                    patch.dict(sys.modules, {"bench": bench, "time": fake_time}),
                    patch("runpy.run_path") as invoke,
                    patch.object(Path, "write_text", autospec=True) as publish,
                    redirect_stdout(output),
                ):
                    exec(run.HOST_PREFLIGHT_SCRIPT, {})
                invoke.assert_called_once_with("bench.py", run_name="__main__")
                target, payload = publish.call_args.args
                self.assertEqual(target, Path("preflight.json"))
                result = json.loads(payload)
                self.assertEqual(result["status"], status)
                self.assertLessEqual(result["seconds"], run.HOST_PREFLIGHT_SETTINGS["host_preflight_max_seconds"])
                self.assertTrue(set(output.getvalue().splitlines()) <= run.HOST_PREFLIGHT_MESSAGES)

    def test_host_samples_are_numeric_and_exclude_process_details(self):
        data = benchmark_result()
        host = {"samples": 2, "gateway_completions": 5, "cpu_peak_pct": 31.7, "swap_peak_mb": None, "load1_peak": 4.2}
        data["tasks"][0]["host"] = dict(host, processes=["private"])
        self.assertEqual(run.validate_result(data, "classic")["tasks"][0]["host"], host)
        for field, value in (("samples", True), ("gateway_completions", 1.2), ("cpu_peak_pct", 101), ("load1_peak", float("nan")),
                             ("cpu_avg_pct", "unavailable"), ("swap_peak_mb", -1)):
            data["tasks"][0]["host"] = host | {field: value}
            with self.subTest(field=field), self.assertRaisesRegex(run.RunError, "host"):
                run.validate_result(data, "classic")

    def test_only_report_fields_are_kept(self):
        data = benchmark_result()
        data["raw_events"] = "Raw output"
        data["artifact_transfer"] = "complete"
        data["tasks"][0]["prompt"] = "Full task prompt"
        data["tasks"][0]["main_py_sha256"] = "0" * 64
        data["tasks"][0]["checks"][0]["stdout"] = "Generated output"
        self.assertEqual(run.validate_result(data, "classic"), benchmark_result())

    def test_wrong_context_harness_id_and_incomplete_result_are_rejected(self):
        changes = (
            ("context", 1048575),
            ("harness", "state"),
            ("suite", "dev"),
            ("id", "../existing"),
            ("tasks", []),
        )
        for key, bad_value in changes:
            with self.subTest(key=key), self.assertRaisesRegex(run.RunError, key):
                run.validate_result(benchmark_result() | {key: bad_value}, "classic")

    def test_validates_reported_effort_and_keeps_existing_results(self):
        low = benchmark_result()
        high = benchmark_result(effort="high") | {"pair_id": "pair-abc", "round_id": "round-abcd"}
        self.assertEqual(run.validate_result(low, "classic"), low)
        self.assertEqual(run.validate_result(high, "classic", effort="high"), high)
        with self.assertRaisesRegex(run.RunError, "round_id"):
            run.validate_result(high | {"round_id": "../outside"}, "classic", effort="high")
        with self.assertRaisesRegex(run.RunError, r"settings\.effort"):
            run.validate_result(low, "classic", effort="high")
        low["settings"].pop("effort")
        with self.assertRaisesRegex(run.RunError, r"settings\.effort"):
            run.validate_result(low, "classic", effort="low")

    def test_dev_validation_keeps_evidence_for_an_incomplete_task(self):
        data = benchmark_result(suite="dev")
        incomplete = data["tasks"][0]
        incomplete["checks"] = []
        incomplete["stages"] = [{"name": "implementation", "passed": None, "stdout": "private log"}]
        classifier = {"bash_successes": 2, "bash_test_runs": 1, "bash_test_successes": 0, "max_input_tokens": 8500}
        incomplete["metrics"].update(classifier)
        result = run.validate_result(data, "classic", "dev")
        self.assertFalse(result["tasks"][0]["passed"])
        self.assertEqual(result["tasks"][0]["stages"], [{"name": "implementation", "passed": None}])
        self.assertEqual({key: result["tasks"][0]["metrics"][key] for key in classifier}, classifier)
        incomplete["passed"] = True
        with self.assertRaisesRegex(run.RunError, "task passed"):
            run.validate_result(data, "classic", "dev")

    def test_dev_transport_and_artifact_publishing(self):
        data = benchmark_result(suite="dev", effort="high")
        slug = data["tasks"][0]["id"]
        fixtures = run._suite_tasks("dev")[slug]["files"]
        test_file = "test_acceptance.py"
        sample = next(name for name in fixtures if name.startswith("samples/"))
        # Storing this source exercises product publishing without ever running it.
        files = {"main.py": "raise RuntimeError('product must remain inert')\n",
                 test_file: fixtures[test_file], sample: fixtures[sample]}
        calls = []

        def execute(arguments, operation, **options):
            calls.append(arguments)
            if operation == "Downloading benchmark result":
                Path(arguments[-1]).write_text(json.dumps(data), encoding="utf-8")
            if operation == "Downloading host preflight result":
                Path(arguments[-1]).write_text(json.dumps(preflight_result()), encoding="utf-8")
            if operation == "Downloading benchmark artifacts":
                Path(arguments[-1]).write_text(json.dumps({"id": data["id"], "tasks": {slug: files}}), encoding="utf-8")

        with tempfile.TemporaryDirectory() as directory:
            with patch.object(run, "_execute", side_effect=execute):
                result, products = run.measure("devbox", "classic", "dev", "high")
            root = Path(directory)
            report = root / "report.html"
            stored = run._save_result(result, root / "history", report, products)
            artifact = root / "artifacts" / data["id"] / slug / "main.py"
            self.assertEqual(artifact.read_text(encoding="utf-8"), files["main.py"])
            self.assertEqual(artifact.stat().st_mode & 0o777, 0o600)
            self.assertEqual((artifact.parent / sample).read_text(encoding="utf-8"), files[sample])
            persisted = json.loads(stored.read_text(encoding="utf-8"))
            self.assertEqual(persisted["artifact_transfer"], "complete")
            self.assertEqual(persisted["tasks"][0]["artifacts"], sorted(files))
            self.assertEqual(persisted["tasks"][0]["main_py_sha256"], sha256(artifact.read_bytes()).hexdigest())
            self.assertNotIn("main_py_sha256", persisted["tasks"][1])
            self.assertIn(f"artifacts/{data['id']}/{slug}/main.py", report.read_text(encoding="utf-8"))
        self.assertEqual(result["host_preflight"], preflight_result())
        self.assertEqual(result["settings"], measured_result(suite="dev", effort="high")["settings"])
        invocation = next(call[-1] for call in calls if "--output result.json" in call[-1])
        self.assertIn("--suite dev --effort high --artifacts-output artifacts.json", invocation)
        self.assertTrue(any(call[1] == "cp" and call[-1].endswith("/dev_tasks.py") for call in calls))

    def test_artifact_errors_keep_validated_dev_result_with_fixed_status(self):
        data = benchmark_result(suite="dev")
        for failed_download in (True, False):
            with self.subTest(failed_download=failed_download), tempfile.TemporaryDirectory() as directory:
                def execute(arguments, operation, **options):
                    if operation == "Downloading benchmark result":
                        Path(arguments[-1]).write_text(json.dumps(data), encoding="utf-8")
                    if operation == "Downloading host preflight result":
                        Path(arguments[-1]).write_text(json.dumps(preflight_result()), encoding="utf-8")
                    if operation == "Downloading benchmark artifacts":
                        if failed_download:
                            raise run.RunError("private transfer detail")
                        Path(arguments[-1]).write_text(json.dumps({"id": "wrong-id", "tasks": {}}), encoding="utf-8")

                with patch.object(run, "_execute", side_effect=execute), redirect_stderr(StringIO()) as stderr:
                    result, products = run.measure("devbox", "classic", "dev")
                self.assertEqual(result, measured_result(suite="dev") | {"artifact_transfer": "unavailable"})
                self.assertEqual(products, {})
                destination = run._save_result(result, Path(directory) / "history", products=products)
                self.assertEqual(json.loads(destination.read_text(encoding="utf-8")), result)
                self.assertFalse((Path(directory) / "artifacts").exists())
                self.assertIn("validated result will be retained", stderr.getvalue())
                self.assertNotIn("private transfer detail", stderr.getvalue())

    def test_artifact_bundle_rejects_unlisted_paths_modified_fixtures_and_nontext(self):
        result = benchmark_result(suite="dev")
        slug = result["tasks"][0]["id"]
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "artifacts.json"
            cases = [
                ({"../main.py": "bad"}, "filename"),
                ({"private.json": "bad"}, "filename"),
                ({"test_acceptance.py": "modified fixture"}, "fixture"),
                ({"main.py": "\x00"}, "text"),
                ({"main.py": "a" * (run.MAX_ARTIFACT_FILE_BYTES + 1)}, "size"),
            ]
            for files, error in cases:
                with self.subTest(error=error):
                    bundle.write_text(json.dumps({"id": result["id"], "tasks": {slug: files}}), encoding="utf-8")
                    with self.assertRaisesRegex(run.RunError, error):
                        run._read_artifacts(bundle, result)

    def test_cli_defaults_to_dev(self):
        with patch.object(run, "measure", side_effect=run.RunError("test")) as measure, \
             patch.object(sys, "argv", ["run.py", "--tunnel", "devbox"]), \
             patch("sys.stdout", new_callable=StringIO), patch("sys.stderr", new_callable=StringIO):
            self.assertEqual(run.main(), 1)
        measure.assert_called_once_with("devbox", "adaptive", "dev", "low", auto_check=True)

    def test_both_efforts_alternate_and_save_shared_pair_ids(self):
        recorded = []

        def measure(tunnel, harness, suite, effort):
            self.assertEqual((tunnel, harness, suite), ("devbox", "classic", "dev"))
            return benchmark_result(harness, suite, effort), {}

        def save(result, history, report, products):
            recorded.append(result)
            return history / f"{result['id']}.json"

        argv = ["run.py", "--tunnel", "devbox", "--harness", "classic", "--effort", "both", "--repeat", "2"]
        with (
            patch.object(run, "measure", side_effect=measure),
            patch.object(run, "_save_result", side_effect=save),
            patch.object(sys, "argv", argv),
            patch("sys.stdout", new_callable=StringIO),
        ):
            self.assertEqual(run.main(), 0)

        self.assertEqual([result["settings"]["effort"] for result in recorded], ["low", "high", "high", "low"])
        first_low, first_high, second_high, second_low = (result["pair_id"] for result in recorded)
        self.assertEqual(first_low, first_high)
        self.assertEqual(second_high, second_low)
        self.assertNotEqual(first_low, second_low)
        self.assertTrue(all("round_id" not in result for result in recorded))

    def test_all_suites_runs_three_rounds_with_one_id_per_round(self):
        recorded = []

        def measure(tunnel, harness, suite, effort, *, auto_check=False):
            self.assertEqual((tunnel, effort), ("devbox", "low"))
            expected = ("adaptive", True) if suite == "dev" else ("classic", False)
            self.assertEqual((harness, auto_check), expected)
            return benchmark_result(harness, suite, effort), {}

        def save(result, history, report, products):
            recorded.append(result)
            return history / f"{result['id']}.json"

        argv = ["run.py", "--tunnel", "devbox", "--suite", "all", "--repeat", "3"]
        with (
            patch.object(run, "measure", side_effect=measure),
            patch.object(run, "_save_result", side_effect=save),
            patch.object(sys, "argv", argv),
            patch("sys.stdout", new_callable=StringIO),
        ):
            self.assertEqual(run.main(), 0)

        self.assertEqual([row["suite"] for row in recorded], ["dev", "smoke"] * 3)
        self.assertEqual([row["harness"] for row in recorded], ["adaptive-auto", "classic"] * 3)
        round_ids = [row["round_id"] for row in recorded]
        self.assertEqual(round_ids[::2], round_ids[1::2])
        self.assertEqual(len(set(round_ids)), 3)
        self.assertTrue(all("pair_id" not in row for row in recorded))

    def test_cli_records_distinct_profiles(self):
        variants = [
            ([], "adaptive", "dev", True, "adaptive-auto"),
            (["--auto-check"], "classic", "dev", True, "auto"),
            (["--harness", "classic", "--auto-check"], "classic", "dev", True, "auto"),
            (["--harness", "classic"], "classic", "dev", False, "classic"),
            (["--harness", "adaptive"], "adaptive", "dev", False, "adaptive"),
            (["--harness", "adaptive", "--auto-check"], "adaptive", "dev", True, "adaptive-auto"),
            (["--harness", "adaptive-auto"], "adaptive", "dev", True, "adaptive-auto"),
            (["--suite", "smoke"], "classic", "smoke", False, "classic"),
        ]
        for flags, harness, suite, auto_check, label in variants:
            with self.subTest(flags=flags):
                argv = ["run.py", "--tunnel", "devbox", *flags]
                result = benchmark_result(harness, suite)
                with (
                    patch.object(run, "measure", return_value=(result, {})) as measure,
                    patch.object(run, "_save_result", return_value=Path("result.json")) as save,
                    patch.object(sys, "argv", argv), patch("sys.stdout", new_callable=StringIO),
                ):
                    self.assertEqual(run.main(), 0)
                kwargs = {"auto_check": True} if auto_check else {}
                measure.assert_called_once_with("devbox", harness, suite, "low", **kwargs)
                self.assertEqual(save.call_args.args[0]["harness"], label)

    def test_all_suites_keep_effort_pairs_separate_within_each_round(self):
        scheduled = list(run._measurements(run.SUITES, "both", 2))
        self.assertEqual(
            [(suite, effort) for suite, effort, _ in scheduled],
            [
                ("dev", "low"), ("smoke", "low"), ("dev", "high"), ("smoke", "high"),
                ("dev", "high"), ("smoke", "high"), ("dev", "low"), ("smoke", "low"),
            ],
        )
        for offset in (0, 4):
            pair = [metadata for _, _, metadata in scheduled[offset:offset + 4]]
            self.assertEqual(len({row["round_id"] for row in pair}), 1)
            self.assertEqual(pair[0]["pair_id"], pair[2]["pair_id"])
            self.assertEqual(pair[1]["pair_id"], pair[3]["pair_id"])
        self.assertEqual(len({row["round_id"] for _, _, row in scheduled}), 2)
        self.assertEqual(len({row["pair_id"] for _, _, row in scheduled}), 4)

    def test_preserves_history_on_collision_and_generates_report(self):
        with tempfile.TemporaryDirectory() as path:
            history = Path(path) / "history"
            report = Path(path) / "report.html"
            data = benchmark_result()
            stored = run._save_result(data, history, report)
            self.assertEqual(json.loads(stored.read_text(encoding="utf-8")), data)
            self.assertIn(data["id"], report.read_text(encoding="utf-8"))
            with self.assertRaisesRegex(run.RunError, "already exists"):
                run._save_result(data | {"model": "another-model"}, history, report)
            self.assertEqual(json.loads(stored.read_text(encoding="utf-8")), data)

    def test_only_required_files_cross_transport(self):
        for harness in ("classic", "state", "guided"):
            with self.subTest(harness=harness):
                calls = []

                def execute(arguments, operation, **options):
                    calls.append(arguments)
                    if operation == "Downloading benchmark result":
                        Path(arguments[-1]).write_text(json.dumps(benchmark_result(harness)), encoding="utf-8")
                    if operation == "Downloading host preflight result":
                        Path(arguments[-1]).write_text(json.dumps(preflight_result()), encoding="utf-8")

                with patch.object(run, "_execute", side_effect=execute):
                    self.assertEqual(run.measure("devbox", harness, "smoke"), (measured_result(harness), {}))
                remote_path = re.search(r"/tmp/pi-qwen-context-[a-f0-9]{32}$", calls[0][-1])[0]
                self.assertEqual(calls[-1], ["vsterm", "run", "devbox", "--", f"rm -rf {remote_path}"])
                state_files = {"step-state.ts", "step-context.mjs"} if harness != "classic" else set()
                if harness == "guided":
                    state_files.add("guided.ts")
                uploads = [call for call in calls if call[1] == "cp" and call[-1].startswith("devbox:")]
                self.assertEqual({Path(call[-1]).name for call in uploads}, {"bench.py", "tasks.py"} | state_files)
                for call in uploads:
                    self.assertTrue(call[-1].startswith(f"devbox:{remote_path}/"))
                remote_invocation = next(call[-1] for call in calls if "--output result.json" in call[-1])
                self.assertIn("--suite smoke --effort low", remote_invocation)
                self.assertEqual("--extension step-state.ts" in remote_invocation, harness != "classic")
                self.assertEqual("--guidance guided.ts" in remote_invocation, harness == "guided")

    def test_progress_filters_other_remote_output(self):
        output = StringIO()
        with redirect_stdout(output):
            run._execute(
                [sys.executable, "-c", 'print("Running route-events"); print("unstructured output")'],
                "test process",
                progress=True,
            )
        self.assertEqual(output.getvalue(), "Running route-events\n")

    def test_invalid_result_is_retained_outside_history(self):
        with tempfile.TemporaryDirectory() as directory:
            result_path = Path(directory) / "result.json"
            def execute(arguments, operation, **options):
                if operation == "Downloading benchmark result":
                    result_path.write_text("{}", encoding="utf-8")

            with patch.object(run, "_execute", side_effect=execute), patch.object(run.tempfile, "mkdtemp", return_value=directory):
                with self.assertRaisesRegex(run.RunError, r"Unvalidated result retained at .*result\.json"):
                    run.measure("devbox", "classic", "smoke")
            self.assertEqual(result_path.read_text(encoding="utf-8"), "{}")

    def test_cleanup_runs_after_upload_failure(self):
        with patch.object(run, "_execute", side_effect=[None, run.RunError("upload failed"), None]) as execute:
            with self.assertRaisesRegex(run.RunError, "upload failed"):
                run.measure("devbox", "classic", "smoke")
        self.assertTrue(execute.call_args.args[0][-1].startswith("rm -rf /tmp/pi-qwen-context-"))

    def test_run_without_model_responses_never_enters_history(self):
        data = benchmark_result()
        for row in data["tasks"]:
            row["metrics"]["turns"] = 0
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "history"
            failed = Path(directory) / "failed"
            report = Path(directory) / "report.html"
            argv = ["run.py", "--tunnel", "devbox", "--suite", "smoke", "--history", str(history), "--output", str(report)]
            with (
                patch.object(run, "measure", return_value=(data, {})),
                patch.object(run, "FAILED", failed),
                patch.object(sys, "argv", argv),
                patch("sys.stdout", new_callable=StringIO),
                patch("sys.stderr", new_callable=StringIO) as stderr,
            ):
                self.assertEqual(run.main(), 1)
            self.assertIn("No model responses", stderr.getvalue())
            self.assertFalse(history.exists())
            self.assertFalse(report.exists())
            self.assertTrue((failed / f"{data['id']}.json").exists())

    def test_command_line_guided_run_and_zero_response_result(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            experiment = project / "experiments" / "context"
            experiment.mkdir(parents=True)
            for name in ("run.py", "tasks.py", "bench.py", "report.py", "guided.ts"):
                shutil.copyfile(run.ROOT / name, experiment / name)
            for name in ("step-state.ts", "step-context.mjs"):
                (project / name).touch()
            data = benchmark_result("guided")
            for row in data["tasks"]:
                row["metrics"]["turns"] = 0
            (project / "benchmark.json").write_text(json.dumps(data), encoding="utf-8")
            (project / "preflight.json").write_text(json.dumps(preflight_result()), encoding="utf-8")

            transport = project / "vsterm"
            transport.write_text(
                """#!/usr/bin/env python3
import json
import shutil
import sys
from pathlib import Path

root = Path(__file__).parent
args = sys.argv[1:]
with (root / "transport.jsonl").open("a") as trace:
    print(json.dumps(args), file=trace)
if args[0] == "cp" and args[1].startswith("devbox:"):
    filename = "preflight.json" if args[1].endswith("/preflight.json") else "benchmark.json"
    shutil.copyfile(root / filename, args[2])
""",
                encoding="utf-8",
            )
            transport.chmod(0o700)
            env = {**os.environ, "PATH": str(project) + os.pathsep + os.environ["PATH"]}
            result = subprocess.run(
                [sys.executable, str(experiment / "run.py"), "--tunnel", "devbox", "--suite", "smoke", "--harness", "guided"],
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("No model responses", result.stderr)
            self.assertFalse((experiment / "history").exists())
            self.assertTrue((project / ".state" / "failed" / f"{data['id']}.json").exists())
            calls = [
                json.loads(line)
                for line in (project / "transport.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            uploads = [args for args in calls if args[0] == "cp" and args[-1].startswith("devbox:")]
            self.assertEqual(
                {Path(args[-1]).name for args in uploads},
                {"bench.py", "tasks.py", "step-state.ts", "step-context.mjs", "guided.ts"},
            )
            self.assertEqual(len({Path(args[-1]).parent for args in uploads}), 1)
            self.assertTrue(any("--extension step-state.ts --guidance guided.ts" in args[-1] for args in calls))


if __name__ == "__main__":
    unittest.main()
