"""Offline preparation checks for the long-context practice workload."""

from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bench
import endurance_run
import long_holdout
import long_workload
import practice_run
import run


REFERENCE_CLI = r"""
import json
import re
import sys

if sys.argv[1:] == ['--evidence']:
    print(json.dumps(EVIDENCE))
    raise SystemExit()

open_incidents = {}
finished = []
for line in sys.stdin:
    if len(fields := line.split()) != 7:
        continue
    seq, level, service, region, trace, code, latency = fields
    if not (re.fullmatch('[0-9]+', seq) and re.fullmatch('[0-9]+', latency)):
        continue
    key = (service, region, trace)
    if level == 'ERROR' and key not in open_incidents:
        open_incidents[key] = {
            'service': service, 'region': region, 'trace': trace,
            'code': code, 'start': int(seq), 'end': None,
        }
    if level == 'RECOVERED' and key in open_incidents:
        completed = open_incidents.pop(key)
        completed['end'] = int(seq)
        finished.append(completed)
finished.extend(open_incidents.values())
print(json.dumps(sorted(finished, key=lambda row: tuple(
    row[name] for name in ('start', 'service', 'region', 'trace')))))
"""


class LongWorkloadTests(unittest.TestCase):
    def test_staging_executes_self_contained_descriptor_without_large_argv(self):
        self.assertIn("rounds-audit", practice_run.source_for("endurance", 13))
        with tempfile.TemporaryDirectory() as directory:
            root = endurance_run.stage(Path(directory), 13, "adaptive")
            desc = root / "dev_tasks.py"
            desc.write_text(practice_run.source_for("long", 13, long_rows=12_000))
            scope = {}
            exec(compile(desc.read_text(), str(desc), "exec"), scope)
            task = scope["TASKS"]["long-log-triage"]
            self.assertEqual(task["long_prompt_bytes"], len(task["prompt"].encode()))
            self.assertGreater(task["long_prompt_bytes"], 500_000)
            self.assertIn("12000 INFO", task["prompt"])
            self.assertEqual(set(task["files"]), {"main.py", "test_acceptance.py"})
            command = bench.pi_command("pi", root / "guard.ts", task["prompt"], True, None, development=True)
            self.assertFalse(any(len(item) >= 500_000 for item in command))
            self.assertIn("1m", command)
            self.assertEqual(run.CONTEXT, 1_048_576)

    @unittest.skipUnless(Path(bench.SANDBOX).exists(), "requires macOS sandbox")
    def test_actual_cli_passes_and_wrong_evidence_is_rejected(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as directory:
            work = Path(directory).resolve()
            script = work / "main.py"
            _, evidence, _ = long_workload.historical_log(11, 200)
            script.write_text(f"EVIDENCE = {evidence!r}\n" + REFERENCE_CLI)
            task = long_workload.tasks_for_seed(11, 200)["long-log-triage"]
            result = task["check"](lambda argv, stdin: bench.inspect_program(work, script, argv, stdin))
            self.assertTrue(all(item["passed"] for item in result))
            self.assertTrue(all(item["passed"] for item in long_holdout.verify(script.read_bytes())))
            script.write_text("EVIDENCE = []\n" + REFERENCE_CLI)
            result = task["check"](lambda argv, stdin: bench.inspect_program(work, script, argv, stdin))
            self.assertEqual([item["name"] for item in result if not item["passed"]], ["historical-evidence"])
            self.assertFalse(any(item["passed"] for item in long_holdout.verify(b'print("[]")\n')))

    def test_rpc_delivers_and_redacts_the_complete_initial_message(self):
        fake_pi = """
import hashlib, json, pathlib, sys
pathlib.Path('guard-ready').touch()
for line in sys.stdin:
    req = json.loads(line)
    message = req['message']
    size = len(message.encode())
    assert size == int(sys.argv[1])
    assert hashlib.sha256(message.encode()).hexdigest() == sys.argv[2]
    print(json.dumps({'type': 'response', 'id': req['id'], 'success': True}), flush=True)
    user = {'role': 'user', 'content': message}
    print(json.dumps({'type': 'message_end', 'message': user}), flush=True)
    model = {'role': 'assistant', 'provider': 'qwen4-lan', 'model': sys.argv[3],
             'usage': {'input': 110000, 'cacheRead': 312, 'cacheWrite': 0}}
    print(json.dumps({'type': 'message_end', 'message': model}), flush=True)
    print(json.dumps({'type': 'agent_end', 'messages': [user, model]}), flush=True)
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = long_workload.tasks_for_seed(13)["long-log-triage"]
            prompt = task["prompt"]
            from hashlib import sha256
            command = [sys.executable, "-c", fake_pi, str(task["long_prompt_bytes"]),
                       sha256(prompt.encode()).hexdigest(), bench.MODEL]
            events = StringIO()
            code = bench.rpc_development(command, root, dict(os.environ, TMPDIR=str(root)),
                                         [prompt], events, pi_timeout=10, long_prompt=True)
            self.assertEqual(code, 0)
            self.assertLess(len(events.getvalue()), 1024)
            self.assertNotIn("Watched trace IDs", events.getvalue())
            context = bench.ContextMetrics(root)
            events.seek(0)
            metrics, _, verified = bench.read_metrics(events, context_metrics=context)
            self.assertTrue(verified)
            self.assertEqual(metrics["max_input_tokens"], 110312)
            self.assertEqual(context.summarize()["input_by_turn"], [110312])

            task_result = {"id": "long-log-triage", "metrics": metrics,
                           "context_metrics": context.summarize(), "passed": True, "checks": []}
            result = {"id": "example", "tasks": [task_result], "settings": {}}
            import types
            descriptor = types.SimpleNamespace(TASKS={"long-log-triage": task})
            with patch.dict(sys.modules, {"dev_tasks": descriptor}), \
                    patch.object(practice_run.run, "_save_result", return_value=root / "result"), \
                    patch.object(Path, "cwd", return_value=root):
                practice_run.save_attempt(result, {}, 13, root, "long", 1, "adaptive-auto", "group", b"source")
            self.assertEqual(task_result["metrics"]["first_input_tokens"], 110312)
            self.assertTrue(task_result["checks"][-1]["passed"])
