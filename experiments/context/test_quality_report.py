"""Офлайн-проверки переносимой сводки practice_run."""

import json
from pathlib import Path
import tempfile
import unittest

import quality_report as report


class QualityReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name) / "practice"

    def write(self, relative, value):
        path = self.data / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def group(self, name, profile, seed, *, memory="24G", model="qwen", effort="low", workload=None,
              accepted=1, elapsed=100, clean=True, timeouts=0, attempts=(True,),
              repair_memory=None, budget=500):
        ids = []
        for index, passed in enumerate(attempts, 1):
            run_id = f"{name}-{index}"
            ids.append(run_id)
            folder = "failed" if passed is False and timeouts else "history"
            self.write(f"{folder}/{run_id}.json", {
                "id": run_id, "practice_group": name, "attempt": index,
                "model": model, "context": 1048576,
                "settings": {"memory": repair_memory if index > 1 and repair_memory else memory, "effort": effort,
                             "workload_sha256": f"{name}-repair" if index > 1 else workload or f"initial-{seed}"},
                "tasks": [{"id": "report-edit", "version": f"stage-{index}", "passed": passed,
                           "metrics": {"timeouts": timeouts if index == 1 else 0}}],
            })
        self.write(f"groups/{name}.json", {
            "harness": profile, "suite": "feedback", "seed": seed, "ids": ids, "budget_seconds": budget,
            "n_tasks": 1, "accepted": accepted, "elapsed_seconds": elapsed, "clean": clean,
            "metrics": {"total_tokens": 7, "timeouts": timeouts},
        })

    def test_profiles_and_arbitrary_seeds_keep_clean_failures_in_time(self):
        self.group("base-one", "classic", 83, accepted=0, elapsed=220, attempts=(False,), timeouts=1)
        self.group("base-two", "classic", 99, elapsed=200)
        self.group("base-three", "classic", 120, elapsed=200)
        self.group("candidate-one", "custom", 83, elapsed=100, attempts=(False, True))
        self.group("candidate-two", "custom", 99, elapsed=150)
        self.group("candidate-three", "custom", 120, elapsed=90, clean=False)
        groups, _, _ = report.load(self.data)
        config = groups[0].config
        slots = report.collect_pairs(groups, "classic", "custom", config)
        self.assertEqual([slot[1] for slot, _, _ in slots], [83, 99, 120])
        self.assertEqual(slots[0][2].first, 0)
        pairs = [(left, right) for _, left, right in slots]
        self.assertEqual(report.timing(pairs), (2, [420, 125], [210, 125], -85))
        html = report.render(self.data, baseline="classic")
        self.assertIn("3/3", html)
        self.assertIn('href="./failed/base-one-1.json"', html)
        self.assertIn("таймаут", html)

    def test_configuration_and_original_workload_are_pair_boundaries(self):
        self.group("base", "classic", 7)
        self.group("adaptive-memory", "adaptive", 7, memory="26G")
        self.group("adaptive-model", "adaptive", 7, model="other")
        self.group("adaptive-effort", "adaptive", 7, effort="high")
        self.group("adaptive-workload", "adaptive", 7, workload="different-original")
        self.group("adaptive-inconsistent", "adaptive", 7, attempts=(False, True), repair_memory="26G")
        groups, _, _ = report.load(self.data)
        config = next(group.config for group in groups if group.profile == "classic")
        slots = report.collect_pairs(groups, "classic", "adaptive", config)
        self.assertEqual(len(slots), 2)
        self.assertTrue(all(left is None or right is None for _, left, right in slots))
        html = report.render(self.data, baseline="classic")
        for label in ("26G", "other", "high", "нет контроля", "нет кандидата", "нет данных для пары"):
            self.assertIn(label, html)

    def test_custom_baseline_and_missing_attempt_are_visible(self):
        self.group("control", "stable", 2)
        self.group("auto", "auto", 2)
        self.write("groups/broken.json", {
            "harness": "auto", "suite": "feedback", "seed": 3, "ids": ["missing"],
            "budget_seconds": 500, "n_tasks": 1, "accepted": 0,
        })
        self.write("history/orphan.json", {"id": "orphan"})
        report.main(["--data", str(self.data), "--baseline", "stable"])
        html = (self.data / "quality.html").read_text(encoding="utf-8")
        self.assertIn("Контроль stable", html)
        self.assertIn("есть пара", html)
        self.assertIn("нет попытки 1", html)
        self.assertIn("Попытки без найденной группы", html)
        self.assertIn('<th scope="col">#</th>', html)

    def test_default_baseline_compares_against_classic(self):
        self.group("combined", "adaptive-auto", 2)
        self.group("classic", "classic", 2)
        report.main(["--data", str(self.data)])
        html = (self.data / "quality.html").read_text(encoding="utf-8")
        self.assertIn("Контроль adaptive-auto", html)
        self.assertIn("есть пара", html)
        self.assertIn("classic", html)

    def test_default_paths_are_relative_to_scripted_project(self):
        project = Path(report.__file__).resolve().parents[2]
        self.assertEqual(report.DEFAULT_DATA, project / ".state" / "practice")
