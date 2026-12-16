import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bench import inspect_program
from endurance import TASKS, _compare_case, tasks_for_seed
from tasks import Case


REFERENCE = r'''
import argparse
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path
import re
import sys


def require(condition):
    if not condition:
        raise ValueError


def text(value):
    return isinstance(value, str) and bool(value)


def natural(value):
    return type(value) is int and value >= 0


def normalize(run):
    require(isinstance(run, dict))
    require(text(run.get("id")) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", run["id"]))
    run.setdefault("suite", "smoke")
    require(run["suite"] in ("dev", "smoke"))
    require(text(run.get("harness")) and text(run.get("model")))
    run.setdefault("fork", run["model"])
    require(text(run["fork"]) and natural(run.get("context")) and run["context"] > 0)
    require(isinstance(run.get("settings"), dict))
    settings = run["settings"]
    settings.setdefault("effort", "low")
    require(settings["effort"] in ("low", "high"))
    require(all(isinstance(settings[k], str) for k in ("memory", "pi_version") if k in settings))
    require(all(text(run[k]) for k in ("round_id", "pair_id") if k in run))
    require(isinstance(run.get("tasks"), list) and bool(run["tasks"]))
    task_ids = set()
    for task in run["tasks"]:
        require(isinstance(task, dict) and text(task.get("id")) and text(task.get("version")))
        require(task["id"] not in task_ids and type(task.get("passed")) is bool)
        task_ids.add(task["id"])
        task.setdefault("checks", [])
        require(isinstance(task["checks"], list))
        require(all(isinstance(check, dict) and type(check.get("passed")) is bool for check in task["checks"]))
        metrics = task.get("metrics")
        require(isinstance(metrics, dict))
        seconds = metrics.get("seconds")
        require(type(seconds) in (int, float) and (type(seconds) is int or math.isfinite(seconds)) and seconds >= 0)
        require(natural(metrics.get("total_tokens")) and natural(metrics.get("turns")))
        require(all(natural(metrics.get(k, 0)) for k in ("errors", "timeouts")))
    return run


def load(directory):
    accepted = []
    rejected = []
    for path in sorted(directory.iterdir()):
        if path.suffix != ".json" or path.is_symlink() or not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rejected.append({"file": path.name, "reason": "invalid_json"})
            continue
        try:
            accepted.append((path.name, normalize(data)))
        except ValueError:
            rejected.append({"file": path.name, "reason": "invalid_run"})
    counts = Counter(run["id"] for _, run in accepted)
    runs = []
    for name, run in accepted:
        if counts[run["id"]] > 1:
            rejected.append({"file": name, "reason": "duplicate_id"})
        else:
            runs.append(run)
    return runs, sorted(rejected, key=lambda error: error["file"])


def metric(run, key):
    return sum(task["metrics"].get(key, 0) for task in run["tasks"])


def reason(run, strict):
    if not metric(run, "turns"):
        return "no_model_response"
    if metric(run, "timeouts"):
        return "timeout"
    if metric(run, "errors"):
        return "execution_error"
    preflight = run.get("host_preflight")
    status = preflight.get("status") if isinstance(preflight, dict) else None
    if status == "busy":
        return "contended"
    for task in run["tasks"]:
        host = task.get("host")
        count = host.get("gateway_completions") if isinstance(host, dict) else None
        if natural(count) and count > task["metrics"]["turns"]:
            return "contended"
    if strict and status != "ready":
        return "preflight_unknown"
    return None


def summary(runs, excluded, options):
    groups = defaultdict(list)
    for run in runs:
        keys = run["suite"], run["settings"]["effort"], run["harness"]
        if run["id"] in excluded:
            continue
        if options.suite and keys[0] != options.suite:
            continue
        if options.effort and keys[1] != options.effort:
            continue
        groups[keys].append(run)
    rows = []
    for (suite, effort, harness), members in sorted(groups.items()):
        tasks = [task for run in members for task in run["tasks"]]
        checks = [check for task in tasks for check in task["checks"]]
        rows.append({
            "suite": suite, "effort": effort, "harness": harness, "runs": len(members),
            "tasks_total": len(tasks), "tasks_passed": sum(task["passed"] for task in tasks),
            "checks_total": len(checks), "checks_passed": sum(check["passed"] for check in checks),
            "seconds": sum(metric(run, "seconds") for run in members),
            "tokens": sum(metric(run, "total_tokens") for run in members),
        })
    return rows


def compatibility(run, paired):
    settings = run["settings"]
    signature = tuple(run[key] for key in ("harness", "model", "fork", "context"))
    signature += (settings.get("memory"), settings.get("pi_version"))
    if paired:
        signature += (tuple(sorted((task["id"], task["version"]) for task in run["tasks"])),)
    return signature


def compare(runs, excluded, paired):
    id_key = "pair_id" if paired else "round_id"
    group_key = "suite" if paired else "effort"
    groups = defaultdict(list)
    for run in runs:
        if id_key in run:
            group = run["suite"] if paired else run["settings"]["effort"]
            groups[run[id_key], group].append(run)
    good, skipped = [], []
    for (identifier, group), members in sorted(groups.items()):
        common = {id_key: identifier, group_key: group}
        sides = {run["settings"]["effort"] if paired else run["suite"]: run for run in members}
        if len(sides) < len(members):
            problem = "duplicate_member"
        elif len(sides) != 2:
            problem = "incomplete"
        elif any(run["id"] in excluded for run in members):
            problem = "ineligible"
        elif compatibility(members[0], paired) != compatibility(members[1], paired):
            problem = "incompatible"
        else:
            problem = None
        if problem:
            skipped.append(common | {"reason": problem})
            continue
        common["harness"] = members[0]["harness"]
        if paired:
            low, high = sides["low"], sides["high"]
            common.update(low_id=low["id"], high_id=high["id"])
            for label, key in (("seconds", "seconds"), ("tokens", "total_tokens")):
                baseline = metric(low, key)
                delta = metric(high, key) - baseline
                common[f"{label}_delta"] = delta
                common[f"{label}_pct"] = 100 * delta / baseline if baseline else None
        else:
            dev, smoke = sides["dev"], sides["smoke"]
            tasks = dev["tasks"] + smoke["tasks"]
            common.update(
                dev_id=dev["id"], smoke_id=smoke["id"],
                seconds=sum(metric(run, "seconds") for run in members),
                tokens=sum(metric(run, "total_tokens") for run in members),
                tasks=len(tasks), passed=sum(task["passed"] for task in tasks),
            )
        good.append(common)
    return {"rows": good, "skipped": skipped}


parser = argparse.ArgumentParser()
parser.add_argument("history", type=Path)
parser.add_argument("command", choices=("inventory", "summary", "rounds", "compare", "exclusions"))
parser.add_argument("--suite", choices=("dev", "smoke"))
parser.add_argument("--effort", choices=("low", "high"))
parser.add_argument("--format", choices=("json", "csv"), default="json")
parser.add_argument("--require-ready", action="store_true")
options = parser.parse_args()
try:
    runs, rejected = load(options.history)
except OSError:
    parser.exit(2, "invalid history\n")
excluded = {run["id"]: result for run in runs if (result := reason(run, options.require_ready))}
if options.command == "inventory":
    report = {"runs": sorted(run["id"] for run in runs), "rejected": rejected}
elif options.command == "summary":
    report = summary(runs, excluded, options)
elif options.command == "exclusions":
    report = [{"id": run_id, "reason": result} for run_id, result in sorted(excluded.items())]
else:
    report = compare(runs, excluded, options.command == "compare")
if options.format == "csv":
    fields = "suite effort harness runs tasks_total tasks_passed checks_total checks_passed seconds tokens".split()
    writer = csv.DictWriter(sys.stdout, fields)
    writer.writeheader()
    writer.writerows(report)
else:
    print(json.dumps(report, indent=4, ensure_ascii=False))
'''


def stage(task, workspace, source):
    for name, contents in task["files"].items():
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
    if source is not None:
        (workspace / "main.py").write_text(source, encoding="utf-8")


def run_python(workspace, argv):
    return subprocess.run(
        [sys.executable, *argv], cwd=workspace, capture_output=True, text=True, timeout=10,
    )


class EnduranceTests(unittest.TestCase):
    def test_reference_passes_visible_and_hidden_for_two_seeds(self):
        for seed in (0, 1):
            with self.subTest(seed=seed), tempfile.TemporaryDirectory() as directory:
                workspace = Path(directory).resolve()
                task = tasks_for_seed(seed)["rounds-audit"]
                stage(task, workspace, REFERENCE)
                visible = run_python(workspace, ["-m", "unittest", "-v"])
                self.assertEqual(visible.returncode, 0, visible.stderr)
                self.assertIn("Ran 6 tests", visible.stderr)
                script = workspace / "main.py"
                inputs = [path for path in workspace.rglob("*.json") if path.is_file()]

                def run(argv, stdin):
                    if Path("/usr/bin/sandbox-exec").is_file():
                        return inspect_program(workspace, script, argv, stdin, inputs)
                    return run_python(workspace, ["main.py", *argv])

                results = task["check"](run)
                self.assertEqual(len(results), 16)
                self.assertEqual(len({row["name"] for row in results}), 16)
                self.assertEqual([row for row in results if not row["passed"]], [])

    def test_workload_contract_and_starter_require_real_changes(self):
        task = TASKS["rounds-audit"]
        self.assertEqual(task["writable"], ["main.py"])
        self.assertEqual(len(task["followups"]), 5)
        for name in task["artifacts"]:
            self.assertIn(name, task["files"])
        for name in task["files"]:
            self.assertTrue(name.isascii())
            self.assertFalse(Path(name).is_absolute())
            self.assertNotIn("..", Path(name).parts)
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            stage(task, workspace, None)
            initial = run_python(workspace, ["-m", "unittest", "-v", "test_acceptance.PhaseOne"])
            self.assertNotEqual(initial.returncode, 0)
            self.assertIn("test_valid_and_broken_files", initial.stderr)

    def test_semantic_scorer_ignores_formatting_but_validates_types_and_counts(self):
        case = Case("compatible", "", '{"seconds": 1.5, "ready": true}\n', ("fixture", "summary"))
        for stdout, expected in (
            ('{ "ready": true, "seconds": 1.50000 }', ""),
            ('{ "ready": 1, "seconds": 1.5 }', "unexpected report data"),
            ('{ "ready": true, "seconds": 3.0 }', "unexpected report data"),
            ("not json", "invalid report format"),
        ):
            with self.subTest(stdout=stdout):
                def run(argv, stdin):
                    return subprocess.CompletedProcess(argv, 0, stdout, "")
                self.assertEqual(_compare_case(run, case), expected)

    def test_seed_changes_values_and_versions_without_changing_stages(self):
        first = tasks_for_seed(0)["rounds-audit"]
        second = tasks_for_seed(1)["rounds-audit"]
        self.assertNotEqual(first["version"], second["version"])
        self.assertNotEqual(first["files"]["fixtures/base/alpha-dev-low.json"],
                            second["files"]["fixtures/base/alpha-dev-low.json"])
        self.assertEqual(first["followups"], second["followups"])
        self.assertEqual(set(first["files"]), set(second["files"]))


if __name__ == "__main__":
    unittest.main()
