"""Local preparation and staging checks for the retention descriptor."""

import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench
import practice_run
import retention
import retention_holdout


REFERENCE = r"""
import argparse,csv,json,sys
from pathlib import Path

p=argparse.ArgumentParser()
p.add_argument("file")
p.add_argument("mode")
p.add_argument("--tenant")
p.add_argument("--at", type=int)
p.add_argument("--default-priority", type=int, default=5)
a=p.parse_args()
def fail(message):
    print(message,file=sys.stderr)
    raise SystemExit(2)

try:
    text=sys.stdin.read() if a.file=="-" else Path(a.file).read_text(encoding="utf-8")
except (OSError,UnicodeError):
    fail("invalid input")
events={}
duplicates=0
for lineno,line in enumerate(text.splitlines(),1):
    try:
        r=json.loads(line)
        for field in ("tenant","source","id","ticket"):
            if not isinstance(r[field],str) or not r[field]:
                raise ValueError()
        if (type(r["at"]) is not int or r["at"]<0 or r["action"] not in ("open","cancel")
                or type(r.get("priority",0)) is not int or r.get("priority",0)<0):
            raise ValueError()
    except (ValueError,TypeError,KeyError):
        fail(f"invalid record: {lineno}")
    identity=(r["tenant"],r["source"],r["id"])
    if identity in events:
        duplicates+=1
    else:
        events[identity]=r
if a.mode=="inventory":
    print(json.dumps({"events":len(events),"duplicates":duplicates}))
    raise SystemExit()
selected=[r for r in events.values() if a.tenant is None or a.tenant==r["tenant"]]
if a.mode=="history":
    keys=("at","tenant","source","ticket","id","action")
    ordered=sorted(selected,key=lambda r:tuple(r[k] for k in keys[:-1]))
    print(json.dumps([{k:r[k] for k in keys} for r in ordered]))
    raise SystemExit()
by_ticket={}
for r in sorted(selected,key=lambda r:(r["at"],r["action"]=="cancel",r["id"])):
    if a.at is not None and r["at"]>a.at:
        continue
    key=tuple(r[k] for k in ("tenant","source","ticket"))
    if r["action"]=="cancel":
        by_ticket.pop(key,None)
    else:
        by_ticket[key]=r
rows=[]
for key,r in sorted(by_ticket.items()):
    rows.append(dict(zip(("tenant","source","ticket","at","priority"),
                         (*key,r["at"],r.get("priority",a.default_priority)))))
if a.mode=="csv":
    writer=csv.DictWriter(sys.stdout,("tenant","source","ticket","at","priority"),lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
elif a.mode=="summary":
    totals={}
    for r in rows:
        group=totals.setdefault(r["tenant"],{"tenant":r["tenant"],"active":0,"priority_total":0})
        group["active"]+=1
        group["priority_total"]+=r["priority"]
    print(json.dumps(list(totals.values())))
else:
    print(json.dumps(rows))
"""


class RetentionTests(unittest.TestCase):
    def test_private_input_is_only_available_to_trusted_verification(self):
        task = retention.tasks_for_seed(11)["delivery-ledger"]
        self.assertEqual(1 + len(task["followups"]), 7)
        private = retention.private_cases(11)
        exported = json.dumps({k: value for k, value in task.items() if k != "check"})
        self.assertTrue(all(not path.startswith("fixtures/validation/") for path in task["files"]))
        for case in private:
            for line in case.files.splitlines():
                record = json.loads(line)
                if record.get("id"):
                    self.assertNotIn(record["id"], exported)
        self.assertEqual(task["writable"], ["main.py"])
        self.assertTrue(all(len(item.files.encode()) < bench.OUTPUT_LIMIT for item in private))

    @unittest.skipUnless(Path(bench.SANDBOX).is_file(), "macOS sandbox is required")
    def test_reference_and_canary_in_program_sandbox(self):
        task = retention.tasks_for_seed(11)["delivery-ledger"]
        with tempfile.TemporaryDirectory(dir="/private/tmp") as directory:
            work = Path(directory).resolve()
            for filename, content in task["files"].items():
                path = work / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
            script = work / "main.py"
            readable = [work / path for path in task["files"] if path != "main.py"]
            script.write_text(REFERENCE)
            result = subprocess.run([sys.executable, "-m", "unittest", "-q", "test_acceptance"],
                                    cwd=work, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            def verify():
                return {item["name"]: item["passed"] for item in task["check"](
                    lambda argv, stdin: bench.inspect_program(work, script, argv, stdin, readable))}
            self.assertTrue(all(verify().values()))
            script.write_text(REFERENCE.replace('r.get("priority",a.default_priority)',
                                                'r.get("priority") or a.default_priority'))
            canary = verify()
            self.assertTrue(canary["active-view"])
            self.assertFalse(canary["priority-zero-and-default"])
            checks = retention_holdout.verify(bench, REFERENCE.encode(), (821, 1771))
            self.assertTrue(all(item["passed"] for item in checks))

    def test_practice_staging_and_group_receipt_without_remote(self):
        from test_practice_run import row

        args = argparse.Namespace(harness="adaptive-auto", effort="low", suite="retention",
                                  seed=17, tunnel="devbox")
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)

            def simulate(argv, cwd, check):
                self.assertTrue(check)
                self.assertEqual(argv[-9], "adaptive-auto")
                self.assertEqual(argv[-1], "600")
                self.assertIn("auto_check=harness in AUTO_PROFILES", argv[3])
                scope = {}
                exec((cwd / "dev_tasks.py").read_text(), scope)
                self.assertEqual(set(scope["TASKS"]), {"delivery-ledger"})
                self.assertEqual(scope["TASKS"]["delivery-ledger"]["version"], "retention1.seed17")
                self.assertTrue((cwd.parents[1] / "adaptive-context.mjs").is_file())
                summary = row(True)
                summary.update(id="delivery-ledger")
                summary["metrics"].update(auto_checks=1, auto_stops=1)
                summary["host"] = {"samples": 2, "memory_pressure_peak": 1,
                                   "gateway_completions": summary["metrics"]["turns"]}
                result = output / "record.json"
                result.write_text(json.dumps({"id": "staged", "tasks": [summary], "context": 1048576,
                                             "settings": {"memory": "26G", "initial_server_paused": False},
                                             "host_preflight": {"status": "ready"}}))
                (cwd / "receipt").write_text(str(result))

            with patch.object(practice_run.subprocess, "run", side_effect=simulate), \
                    contextlib.redirect_stdout(io.StringIO()):
                status = practice_run.execute(args, output, args.harness)
            self.assertEqual(status, 0)
            group, = (output / "groups").glob("*.json")
            summary = json.loads(group.read_text())
            self.assertEqual(summary["accepted"], 1)
            self.assertEqual(summary["ids"], ["staged"])
            self.assertEqual(summary["auto_stops"], 1)
            self.assertEqual(summary["suite"], "retention")
            self.assertEqual(summary["budget_seconds"], 660)
            self.assertTrue(summary["clean"])


if __name__ == "__main__":
    unittest.main()
