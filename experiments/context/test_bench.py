import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import bench


class BenchTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is required to exercise the generated Pi guard")
    def test_working_guard_projects_without_registering_tools(self):
        for module in ("working-context.mjs", "working-v2.mjs"):
            with self.subTest(module=module):
                self.check_working_guard(module)

    def check_working_guard(self, module):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projection = Path(bench.__file__).resolve().parents[2] / module
            typebox = root / "node_modules" / "typebox"
            typebox.mkdir(parents=True)
            (typebox / "package.json").write_text('{"type":"module","exports":"./index.js"}', encoding="utf-8")
            (typebox / "index.js").write_text("export const Type = {};", encoding="utf-8")
            counters = root / "projections.json"
            guard = root / "guard.mjs"
            config = {"files": [], "writable": ["main.py"], "socket": None, "state": False, "effort": "low"}
            guard.write_text(bench.render_guard(config, projection, counters), encoding="utf-8")
            self.assertFalse((root / "working-context.mjs").exists())
            self.assertFalse((root / "working-v2.mjs").exists())
            script = """
import assert from "node:assert/strict";
import guard from "./guard.mjs";
const hooks = new Map();
guard({
  on(name, hook) { hooks.set(name, hook); },
  registerTool() { assert.fail("A tool was registered"); },
});
assert.equal(hooks.get("context")({ messages: [] }), undefined);
const messages = [
  { role: "user", content: "Read the report." },
  { role: "assistant", content: [{ type: "toolCall", id: "read-1", name: "read", arguments: { path: "report.py" } }] },
  { role: "toolResult", toolCallId: "read-1", toolName: "read", isError: false, content: "Previous file contents." },
  { role: "assistant", stopReason: "stop", content: "The report is ready." },
  { role: "user", content: "Continue." },
];
const workingV2 = process.argv[1] === "working-v2.mjs";
if (workingV2) {
  assert.equal(hooks.get("context")({ messages }), undefined);
  const nextPhase = [...messages.slice(1, -1), { role: "user", content: "One more." }];
  messages.push(...nextPhase);
}
const projected = hooks.get("context")({ messages }).messages;
if (workingV2) {
  assert.deepEqual(projected.slice(0, 4), messages.slice(0, 4));
  assert.equal(projected.length, 7);
  assert.match(projected[5].content[0].text, /read: 1 succeeded/);
} else {
  assert.equal(projected.length, 3);
  assert.match(projected[1].content[0].text, /read: 1 succeeded/);
}
assert.equal(projected.at(-1), messages.at(-1));
assert.ok(hooks.has("tool_call"));
"""
            subprocess.run(["node", "--input-type=module", "-e", script, module], cwd=root,
                           check=True, capture_output=True, timeout=10)
            calls = 3 if module == "working-v2.mjs" else 2
            self.assertEqual(bench.read_projection_counts(counters, calls),
                             {"projection_calls": calls, "projection_changes": 1})

    def test_projection_counters_reject_inactive_or_inconsistent_hook(self):
        with tempfile.TemporaryDirectory() as directory:
            counters = Path(directory) / "projections.json"
            with self.assertRaisesRegex(bench.BenchmarkError, "working context hook"):
                bench.read_projection_counts(counters, 1)
            for calls, changes in ((0, 0), (1, 0), (2, 3), (2, -1), (True, 0)):
                with self.subTest(calls=calls, changes=changes):
                    counters.write_text(json.dumps({"projection_calls": calls, "projection_changes": changes}),
                                        encoding="utf-8")
                    with self.assertRaisesRegex(bench.BenchmarkError, "working context hook"):
                        bench.read_projection_counts(counters, 2)

    def test_accumulates_assistant_usage_and_tool_outcomes(self):
        message = {
            "role": "assistant",
            "provider": "qwen4-lan",
            "model": bench.MODEL,
            "stopReason": "toolUse",
            "usage": {"input": 87, "output": 19, "cacheRead": 5, "cacheWrite": 7, "totalTokens": 118},
        }
        events = [
            {"type": "message_update", "message": message},
            {"type": "message_end", "message": message},
            {"type": "tool_execution_end", "toolName": "step_state", "isError": False},
            {"type": "tool_execution_end", "toolName": "write", "isError": True},
            {"type": "message_end", "message": {
                **message,
                "stopReason": "stop",
                "content": [{"type": "text", "text": "I cannot complete this request."}],
            }},
        ]
        metrics, tools, verified = bench.read_metrics(map(json.dumps, events))
        self.assertTrue(verified)
        self.assertEqual(tools, {"step_state": 1, "write": 1})
        self.assertEqual(metrics["turns"], 2)
        self.assertEqual(metrics["total_tokens"], 236)
        self.assertEqual(metrics["input"], 174)
        self.assertEqual(metrics["output"], 38)
        self.assertEqual(metrics["cache_read"], 10)
        self.assertEqual(metrics["cache_write"], 14)
        self.assertEqual(metrics["tool_errors"], 1)
        self.assertEqual(metrics["refusals"], 1)

    def test_rejects_a_response_from_another_model(self):
        event = {"type": "message_end", "message": {
            "role": "assistant", "provider": "qwen4-lan", "model": "unexpected",
        }}
        with self.assertRaises(bench.BenchmarkError):
            bench.read_metrics([json.dumps(event)])

    def test_guided_harness_loads_checkpoint_tool_before_its_guidance(self):
        command = bench.pi_command(
            "pi-qwen4-remote", Path("guard.ts"), "task prompt", True,
            Path("step-state.ts"), Path("guided.ts"),
        )
        self.assertEqual(command[command.index("--tools") + 1], "read,write,step_state")
        loaded = [command[index + 1] for index, token in enumerate(command) if token == "-e"]
        self.assertEqual(loaded, ["guard.ts", "step-state.ts", "guided.ts"])
        self.assertEqual(command[-2:], ["-p", "task prompt"])

    def test_effort_is_passed_to_remote_wrapper_and_defaults_to_low(self):
        arguments = ("pi-qwen4-remote", Path("guard.ts"), "prompt", False, None)
        for effort, options in (("low", {}), ("high", {"effort": "high"})):
            argv = bench.pi_command(*arguments, **options)
            wrapper = argv[:argv.index("--")]
            self.assertEqual(wrapper[wrapper.index("--effort") + 1], effort)

    def test_bash_summary_records_test_evidence_and_per_request_input(self):
        events = [
            {"type": "benchmark_stage", "name": "phase_1"},
            {"type": "message_end", "message": {
                "role": "assistant", "provider": "qwen4-lan", "model": bench.MODEL,
                "usage": {"input": 44, "cacheRead": 18, "cacheWrite": 2},
            }},
            {"type": "tool_execution_end", "toolName": "bash", "result": {
                "details": {"benchmarkBash": True, "exitCode": 0, "test": True, "testPassed": False},
            }},
            {"type": "tool_execution_end", "toolName": "bash", "result": {
                "details": {"benchmarkBash": True, "exitCode": 0, "test": True},
            }},
        ]
        stages = []
        metrics, tools, _ = bench.read_metrics(map(json.dumps, events), stages)
        self.assertEqual(stages, [{"name": "phase_1", "passed": True}])
        self.assertEqual(tools, {"bash": 2})
        self.assertEqual(metrics["bash_test_successes"], 1)
        self.assertEqual(metrics["tool_errors"], 0)
        self.assertEqual(metrics["bash_test_runs"], 2)
        self.assertEqual(metrics["max_input_tokens"], 64)

    def test_artifacts_omit_symlinks_and_unlisted_files(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder).resolve()
            (work / "main.py").write_text("print('ok')")
            (work / "sample.txt").symlink_to(work / "main.py")
            (work / "unlisted.txt").write_text("not exported")
            self.assertEqual(
                bench.safe_artifacts(work, {"artifacts": ["sample.txt", "main.py"]}),
                {"main.py": "print('ok')"},
            )

    @unittest.skipUnless(Path(bench.SANDBOX).is_file(), "requires macOS sandbox-exec")
    def test_bash_sandbox_runs_tests_protects_fixtures_and_blocks_external_data(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            work = root / "project"
            binaries = root / "bin"
            work.mkdir()
            binaries.mkdir()
            (binaries / "python3").symlink_to(Path(bench.sys.executable).resolve())
            test_file = work / "test_probe.py"
            test_file.write_text(
                "import unittest\nclass Probe(unittest.TestCase):\n"
                " def test_works(self): self.assertEqual(1, 1)\n"
            )
            outside = root / "secret.txt"
            outside.write_text("private")
            profile = bench.bash_policy(work, binaries, [test_file])
            processes = bench.subprocess.check_output(
                ["/bin/ps", "-U", str(bench.os.getuid()), "-o", "pid="], text=True,
            )
            def run(command):
                return bench.bash_response(command, 4, work, binaries, profile, len(processes.splitlines()) + 24)

            self.assertTrue(run("python3 -m unittest -v")["test"])
            self.assertTrue(run("cd . && python3 -m unittest -v 2>&1")["testPassed"])
            self.assertFalse(run("python3 -m unittest -v __main__")["test"])
            self.assertIsNone(bench.test_evidence("echo python3 -m unittest", "Ran 1 test in 0.0s\n\nOK\n"))
            self.assertEqual(run("echo probe > main.py && cat main.py")["output"], "probe\n")
            for command in [f"cat {outside}", f"echo nope > {outside}", "echo nope > test_probe.py"]:
                outcome = run(command)
                self.assertNotEqual(outcome["code"], 0)
                self.assertIn("Operation not permitted", outcome["output"])

    @unittest.skipUnless(Path(bench.SANDBOX).is_file(), "requires macOS sandbox-exec")
    def test_sandbox_denies_external_operations_and_allows_fixture_reads(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder).resolve()
            bench.verify_sandbox(workspace)
            fixture = workspace / "fixture.txt"
            fixture.write_text("fixture")
            script = workspace / "main.py"
            script.write_text(
                "import sys\n"
                "print(sys.argv[1], input(), open('fixture.txt').read())\n"
            )
            completed = bench.inspect_program(workspace, script, ["arg"], "stdin\n", [fixture])
            self.assertEqual(completed.returncode, 0)
            self.assertEqual(completed.stdout, "arg stdin fixture\n")


if __name__ == "__main__":
    unittest.main()
