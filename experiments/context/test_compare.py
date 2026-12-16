"""Regression tests for explicit context comparison blocks and protocol decisions."""
import argparse
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import compare


class CompareTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.history = self.root / "history"
        self.artifacts = self.root / "artifacts"
        self.history.mkdir()
        self.artifacts.mkdir()
        self.heldout_fail = set()
        self.heldout_unavailable = set()
        patcher = patch.object(compare.holdout, "score_bundles", side_effect=self.score_bundles)
        self.addCleanup(patcher.stop)
        self.scorer = patcher.start()

    def score_bundles(self, paths):
        results = []
        for path in paths:
            tasks = {}
            for task in compare.holdout.TASKS:
                error = ""
                if path.name in self.heldout_unavailable:
                    error = "product unavailable"
                elif path.name in self.heldout_fail and task == compare.ACCESS:
                    error = "unexpected stdout"
                tasks[task] = {"checks": [{"name": "independent", "passed": not error, "error": error}]}
            results.append({"bundle": path.name, "tasks": tasks})
        return results

    def make_round(self, name, stamp, *, harness="classic", effort="low", tokens=100, runtime=10, pressure=1,
                   settings=None, model="qwen4-test", task_version="1", failed_access=False, missing_phase=False):
        files = []
        start = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=stamp)
        for index, suite in enumerate(("dev", "smoke")):
            run_id = f"{name}-{suite}"
            tasks = []
            task_ids = compare.holdout.TASKS if suite == "dev" else [f"smoke-{n}" for n in range(4)]
            for task_id in task_ids:
                access = task_id == compare.ACCESS
                passed = not (access and failed_access)
                metrics = {
                    "turns": 3, "total_tokens": tokens, "input": 80, "output": 20, "cache_read": 10,
                    "cache_write": 2, "max_input_tokens": 300, "tool_calls": 2, "tool_errors": 0,
                    "refusals": 0, "errors": 0, "timeouts": 0, "program_timeouts": 0,
                    "bash_test_runs": 1, "bash_test_successes": 1,
                }
                if runtime is not None:
                    metrics["seconds"] = runtime
                task = {"id": task_id, "version": task_version, "passed": passed, "metrics": metrics,
                        "checks": [{"name": "visible", "passed": True}, {"name": "hidden", "passed": passed}],
                        "host": {"samples": 2, "gateway_completions": 3, "memory_pressure_peak": pressure}}
                if access:
                    task["stages"] = [{"name": phase, "passed": None if missing_phase and phase == "phase_3" else True}
                                      for phase in compare.ACCESS_STAGES]
                tasks.append(task)
            run = {
                "id": run_id, "round_id": name, "suite": suite, "harness": harness, "model": model,
                "fork": "local/test", "context": 1_048_576, "timestamp": (start + timedelta(seconds=index)).isoformat(),
                "settings": {"effort": effort, "initial_server_paused": False, "pi_version": "1.10", "memory": "balanced",
                             "sampling": "server defaults", "max_tokens": 16_384, **(settings or {})},
                "host_preflight": {"status": "ready"}, "tasks": tasks,
            }
            path = self.history / f"{run_id}.json"
            path.write_text(json.dumps(run), encoding="utf-8")
            files.append(path)
            if suite == "dev":
                for task_id in task_ids:
                    product = self.artifacts / run_id / task_id / "main.py"
                    product.parent.mkdir(parents=True)
                    product.write_bytes(b"# Synthetic product for a mocked held-out scorer.\n")
        return files

    def add_digests(self, rounds):
        for round_id in rounds:
            run_id = f"{round_id}-dev"
            path = self.history / f"{run_id}.json"
            result = json.loads(path.read_text(encoding="utf-8"))
            result["artifact_transfer"] = "complete"
            for task in result["tasks"]:
                product = self.artifacts / run_id / task["id"] / "main.py"
                task["main_py_sha256"] = sha256(product.read_bytes()).hexdigest()
            path.write_text(json.dumps(result), encoding="utf-8")

    def sides(self, a_count=2, b_count=2, **candidate):
        a = [f"round-a-{i}" for i in range(a_count)]
        b = [f"round-b-{i}" for i in range(b_count)]
        for i, name in enumerate(a):
            self.make_round(name, i)
        for i, name in enumerate(b, start=10):
            self.make_round(name, i, **{"harness": "guided", "tokens": 95, **candidate})
        return a, b

    def options(self, a, b, **changes):
        options = {"a": a, "b": b, "history": self.history, "effort": "low", "artifacts": self.artifacts,
                   "gateway_only": False, "a_bundles": None, "b_bundles": None, "repeat_a": None,
                   "repeat_b": None, "repeat_a_bundles": None, "repeat_b_bundles": None}
        return argparse.Namespace(**{**options, **changes})

    def test_token_and_time_boundaries_with_different_sample_sizes(self):
        a, b = self.sides(a_count=3, runtime=11)
        result = compare.analyse(self.options(a, b))
        self.assertEqual(result["decision"], "exploratory_win")
        self.assertFalse(result["keep"])
        search = result["search"]
        self.assertEqual(search["deltas"], {"total_tokens_pct": -5, "seconds_pct": 10})
        self.assertEqual(search["a"]["acceptance"]["tasks"]["passed"], 21)
        self.assertEqual(search["b"]["acceptance"]["tasks"]["passed"], 14)
        self.assertEqual(search["b"]["metrics"]["bash_test_runs"], {"n": 2, "median": 3, "sd": 0, "cv_pct": 0})
        self.assertTrue(search["criteria"]["task_rate"])
        self.assertEqual(search["a"]["held_out"]["provenance"]["status"], "unverified")
        self.assertEqual(len(search["a"]["held_out"]["provenance"]["unverified_products"]), 9)
        self.assertIn("provenance is unverified", result["warnings"][0])

    def test_speedup_can_win_without_token_increase(self):
        a, b = self.sides(tokens=100, runtime=9)
        result = compare.analyse(self.options(a, b))
        self.assertEqual(result["decision"], "exploratory_win")
        self.assertEqual(result["search"]["deltas"]["seconds_pct"], -10)

    def test_token_reduction_beyond_runtime_cap_does_not_win(self):
        a, b = self.sides(tokens=90, runtime=11.001)
        result = compare.analyse(self.options(a, b))
        self.assertEqual(result["decision"], "rejected")
        self.assertEqual(result["reasons"], ["efficiency"])

    def test_holdout_and_access_stage_regressions_block_cheaper_candidate(self):
        a, b = self.sides(tokens=80, missing_phase=True)
        self.heldout_fail.add(f"{b[0]}-dev")
        result = compare.analyse(self.options(a, b))
        self.assertEqual(result["decision"], "rejected")
        self.assertEqual(result["reasons"], ["access_triage", "held_out_rate", "held_out_access_triage"])
        self.assertFalse(result["keep"])

    def test_unavailable_heldout_product_refuses_comparison(self):
        a, b = self.sides()
        self.heldout_unavailable.add(f"{a[0]}-dev")
        with self.assertRaisesRegex(compare.ComparisonError, "Held-out product or sandbox unavailable"):
            compare.analyse(self.options(a, b))

    def test_n_one_and_incomplete_explicit_rounds_refuse_before_scoring(self):
        a, b = self.sides(b_count=1)
        argv = ["compare.py", "--history", str(self.history), "--effort", "low", "--a", *a, "--b", *b,
                "--artifacts", str(self.artifacts)]
        with patch.object(sys, "argv", argv), redirect_stdout(StringIO()) as output:
            self.assertEqual(compare.main(), 2)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["decision"], "unavailable")
        self.assertFalse(payload["keep"])
        self.assertIn("A=2, B=1", payload["reasons"][0])
        with self.assertRaisesRegex(compare.ComparisonError, "needs both a dev and a smoke"):
            compare.analyse(self.options([str(self.history / f"{a[0]}-dev.json")], b))
        self.scorer.assert_not_called()

    def test_mismatches_and_overlaps_are_refused(self):
        a, b = self.sides()
        with self.assertRaisesRegex(compare.ComparisonError, "one comparison block"):
            compare.analyse(self.options(a, [a[0], b[0]]))
        path = self.history / f"{b[0]}-dev.json"
        original = json.loads(path.read_text(encoding="utf-8"))
        for field, value, message in [
            ("model", "another", "model, fork or recorded settings"),
            ("settings", {**original["settings"], "max_tokens": 8192}, "model, fork or recorded settings"),
            ("settings", {**original["settings"], "effort": "high"}, "needs both a dev and a smoke"),
            ("tasks", [{**task, "version": "2"} for task in original["tasks"]], "task ids or versions"),
        ]:
            with self.subTest(field=field, message=message):
                path.write_text(json.dumps({**original, field: value}), encoding="utf-8")
                with self.assertRaisesRegex(compare.ComparisonError, message):
                    compare.analyse(self.options(a, b))
        self.scorer.assert_not_called()

    def test_gateway_sample_has_no_timing_and_can_only_be_exploratory(self):
        a, b = ["round-a-0", "round-a-1"], ["round-b-0", "round-b-1"]
        for i, key in enumerate(a + b):
            self.make_round(key, i, pressure=2, runtime=None, tokens=100 if i < 2 else 95)
        with self.assertRaisesRegex(compare.ComparisonError, "not a clean timing run"):
            compare.analyse(self.options(a, b))
        result = compare.analyse(self.options(a, b, gateway_only=True))
        self.assertEqual(result["mode"], "gateway_token_only")
        self.assertEqual(result["decision"], "exploratory_win")
        self.assertFalse(result["keep"])
        self.assertEqual(result["search"]["deltas"], {"total_tokens_pct": -5})
        self.assertNotIn("seconds", result["search"]["b"]["metrics"])

    def test_fresh_b_can_reuse_five_controls_after_clean_search(self):
        a, b = self.sides(a_count=5)
        self.make_round("round-new", 20, harness="guided", tokens=94)
        result = compare.analyse(self.options(a, b, repeat_b=["round-new"]))
        self.assertEqual(result["decision"], "keep")
        self.assertTrue(result["keep"])
        self.assertEqual(result["confirmation"]["b"]["n"], 1)
        self.assertEqual([len(call.args[0]) for call in self.scorer.call_args_list], [5, 2, 1])
        with self.assertRaisesRegex(compare.ComparisonError, "five frozen control rounds"):
            compare.analyse(self.options(a[:2], b, repeat_b=["round-new"]))

    def test_heldout_regression_in_fresh_b_prevents_keep(self):
        a, b = self.sides(a_count=5)
        self.make_round("round-new", 20, harness="guided", tokens=94)
        self.heldout_fail.add("round-new-dev")
        result = compare.analyse(self.options(a, b, repeat_b=["round-new"]))
        self.assertTrue(result["search"]["criteria"]["held_out_rate"])
        self.assertFalse(result["confirmation"]["criteria"]["held_out_rate"])
        self.assertEqual(result["decision"], "rejected")
        self.assertFalse(result["keep"])

    def test_exact_explicit_bundles_map_to_selected_dev_ids(self):
        a, b = self.sides()
        explicit = [str(self.history / f"{item}-{suite}.json") for item in a for suite in ("dev", "smoke")]
        bundled_a = [self.artifacts / f"{item}-dev" for item in reversed(a)]
        bundled_b = [self.artifacts / f"{item}-dev" for item in b]
        options = self.options(explicit, b, artifacts=None, a_bundles=bundled_a, b_bundles=bundled_b)
        self.assertEqual(compare.analyse(options)["decision"], "exploratory_win")
        snapshots = self.scorer.call_args_list[0].args[0]
        self.assertEqual([path.name for path in snapshots], [path.name for path in reversed(bundled_a)])
        self.assertTrue(all(path.parent != self.artifacts for path in snapshots))
        options.b_bundles = bundled_b[:1]
        with self.assertRaisesRegex(compare.ComparisonError, "match every selected dev run id"):
            compare.analyse(options)

    def test_hashed_product_is_scored_from_the_exact_verified_snapshot(self):
        a, b = self.sides()
        self.add_digests(a + b)
        source = self.artifacts / f"{b[0]}-dev" / compare.ACCESS / "main.py"
        original = source.read_bytes()

        def score_after_original_changes(paths):
            source.write_bytes(b"# Changed after verification.\n")
            for path in paths:
                if path.name == source.parent.parent.name:
                    self.assertEqual((path / compare.ACCESS / "main.py").read_bytes(), original)
            return self.score_bundles(paths)

        with patch.object(compare.holdout, "score_bundles", side_effect=score_after_original_changes):
            result = compare.analyse(self.options(a, b))
        self.assertNotIn("warnings", result)
        self.assertEqual(result["search"]["b"]["held_out"]["provenance"], {
            "status": "verified", "verified_products": 6, "unverified_products": [],
        })

    def test_modified_hashed_product_is_refused_before_any_heldout_runs(self):
        a, b = self.sides()
        self.add_digests(a + b)
        source = self.artifacts / f"{b[0]}-dev" / compare.ACCESS / "main.py"
        source.write_bytes(b"# Modified product.\n")
        with self.assertRaisesRegex(compare.ComparisonError, "SHA-256 mismatch"):
            compare.analyse(self.options(a, b))
        self.scorer.assert_not_called()

    def test_failed_transfer_and_unhashed_new_run_refuse_unrelated_bundle(self):
        a, b = self.sides()
        path = self.history / f"{b[0]}-dev.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        for status, message in [("unavailable", "Artifact transfer was unavailable"),
                                ("complete", "Generated main.py was unavailable")]:
            with self.subTest(status=status):
                path.write_text(json.dumps({**data, "artifact_transfer": status}), encoding="utf-8")
                with self.assertRaisesRegex(compare.ComparisonError, message):
                    compare.analyse(self.options(a, b))
        self.scorer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
