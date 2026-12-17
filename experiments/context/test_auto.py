"""Local tests for automatic completion, with no model server."""

import io
from hashlib import sha256
import json
import os
from contextlib import nullcontext
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import bench
import bridge
import run


class AutoCheckTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.work = self.root / "project"
        self.work.mkdir()
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()
        self.script = self.work / "main.py"

    def gate(self, task_id="program", checks=None):
        self.script.write_text("print('starter')\n")
        task = {"check": checks or self.check_output}
        self.gate_instance = bench.AutoCheck(self.runtime, task_id, task, self.work, self.script, {}, ())
        self.script.write_text("print(input()[::-1])\n")
        return self.gate_instance

    @staticmethod
    def check_output(run):
        result = run([], "help\n")
        return [{"name": "hidden", "passed": result.returncode == 0 and result.stdout == "pleh\n"}]

    def test_hidden_program_checks_run_in_real_sandbox(self):
        gate = self.gate()
        self.assertTrue(gate.verify())
        self.assertEqual(gate.accepted_source, self.script.read_bytes())
        self.assertEqual(gate.checked, 1)
        self.assertFalse(gate.verify())
        self.assertEqual(gate.checked, 1)

    def test_failed_program_or_source_check_is_not_accepted(self):
        gate = self.gate()
        self.script.write_text("print('wrong')\n")
        self.assertFalse(gate.verify())
        self.script.write_text("print(input()[::-1]) # changed\n")
        gate.task["check_source"] = lambda source: [{"name": "structure", "passed": False}]
        self.assertFalse(gate.verify())
        self.assertEqual(gate.checked, 2)

    def test_browser_callback_is_required_and_rejects_source_changed_during_check(self):
        gate = self.gate("browser-report")
        with patch.object(bench, "browser_accepted", return_value=False) as verify:
            self.assertFalse(gate.verify())
            verify.assert_called_once_with("pleh\n")
        self.script.write_text("print(input()[::-1]) # next version\n")

        def browser(stdout):
            self.assertEqual(stdout, "pleh\n")
            self.script.write_text("print('changed while browser was open')\n")
            return True

        with patch.object(bench, "browser_accepted", side_effect=browser):
            self.assertFalse(gate.verify())
        self.assertIsNone(gate.accepted_source)

    def test_shell_cannot_read_runtime_or_connect_to_existing_broker(self):
        gate = self.gate()
        with bench.development_shell(self.runtime, self.work, (), gate.nonce) as socket:
            ready = gate.ready
            ready.write_text("private")
            code = (
                "import socket,sys; s=socket.socket(socket.AF_UNIX); "
                "assert s.connect_ex(sys.argv[1]) != 0; "
                "print('blocked')"
            )
            import shlex
            rules = bench.bash_policy(self.work, self.runtime / "bin", ())
            command = f"python3 -c {shlex.quote(code)} {shlex.quote(str(socket))}"
            self.assertEqual(bench.bash_response(command, 2, self.work, self.runtime / "bin", rules, 256)["code"], 0)
            command = f"cat {shlex.quote(str(ready))}"
            self.assertNotEqual(bench.bash_response(command, 2, self.work, self.runtime / "bin", rules, 256)["code"], 0)
            gate.reply(1, True)
            for protected in (ready, bench.auto_reply_path(self.runtime, 1)):
                code = "import os,sys; os.stat(sys.argv[1])"
                command = f"python3 -c {shlex.quote(code)} {shlex.quote(str(protected))}"
                self.assertNotEqual(bench.bash_response(command, 2, self.work, self.runtime / "bin", rules, 256)["code"], 0)

    def test_rpc_consumes_all_prompts_preserves_usage_and_exits_on_approval(self):
        gate = self.gate()
        helper = self.root / "simulated-rpc.py"
        helper.write_text(RPC_HELPER)
        events = io.StringIO()
        args = [sys.executable, str(helper), str(self.runtime), gate.nonce, str(bench.AUTO_EXIT)]
        status = bench.rpc_development(args, self.work, dict(os.environ, TMPDIR=str(self.runtime)),
                                       ["first", "final"], events, auto=gate)
        self.assertEqual(status, 0)
        self.assertEqual((gate.checked, gate.stopped), (1, 1))
        stages = []
        metrics, tools, verified = bench.read_metrics(events.getvalue().splitlines(), stages)
        self.assertTrue(verified)
        self.assertEqual([stage["name"] for stage in stages], ["phase_1", "phase_2"])
        self.assertEqual(metrics["total_tokens"], 32)
        self.assertEqual(tools, {"edit": 1, "bash": 2})
        self.assertNotIn(gate.nonce, events.getvalue())
        self.assertFalse(json.loads(bench.auto_reply_path(self.runtime, 1).read_text()))
        self.assertTrue(json.loads(bench.auto_reply_path(self.runtime, 2).read_text()))

    @unittest.skipUnless(shutil.which("node"), "needs Node for the Pi extension")
    def test_real_guard_waits_for_broker_and_stops_before_next_turn(self):
        gate = self.gate()
        helper = self.root / "simulated-extension-runner.mjs"
        with bench.development_shell(self.runtime, self.work, (), gate.nonce) as socket:
            source = bench.render_guard({"auto": gate.config(), "socket": str(socket), "files": [],
                                         "writable": ["main.py"], "ready": str(self.runtime / "guard-ready"),
                                         "effort": "low", "state": False})
            # Stub package registration only. Run the real context hook, RPC and UNIX broker.
            source = source.replace('import { Type } from "typebox";',
                                    "const Type = {Object() {}, String() {}, Optional() {}, Number() {}};")
            source = source.replace("export default function (pi)", "function extension(pi)")
            helper.write_text(source + NODE_DRIVER)
            events = io.StringIO()
            code = bench.rpc_development([shutil.which("node"), str(helper)], self.work,
                                         dict(os.environ, TMPDIR=str(self.runtime)), ["first", "final"],
                                         events, auto=gate)
        self.assertEqual(code, 0)
        self.assertEqual((gate.checked, gate.stopped), (1, 1))
        statuses = [json.loads(line)["type"] for line in events.getvalue().splitlines()]
        self.assertEqual(statuses.count("benchmark_stage"), 2)
        self.assertEqual(statuses.count("agent_end"), 1)
        self.assertEqual(statuses.count("tool_execution_end"), 3)

    def test_automatic_stop_still_repeats_program_and_source_checks(self):
        calls = []

        def check(run):
            calls.append("program")
            return self.check_output(run)

        def check_source(source):
            calls.append("source")
            return [{"name": "source-check", "passed": len(calls) == 2}]

        def rpc(command, work, env, prompts, events, *, auto, pi_timeout):
            (work / "main.py").write_text("print(input()[::-1])\n")
            self.assertTrue(auto.verify())
            auto.stopped = 1
            for event in [
                {"type": "message_end", "message": {"role": "assistant", "provider": "qwen4-lan",
                    "model": bench.MODEL}},
                {"type": "tool_execution_end", "toolName": "edit", "isError": False},
            ]:
                events.write(json.dumps(event) + "\n")
            return 0

        task = {"prompt": "test", "version": "1", "check": check,
                "check_source": check_source, "artifacts": ("main.py",)}
        run_home = self.root / "benchmark"
        run_home.mkdir()
        with patch.multiple(bench, pi_permissions=lambda *args: [], pi_command=lambda *args: [],
                            development_launcher=lambda *args: ([], {}),
                            development_shell=lambda *args, **kwargs: nullcontext(self.runtime / "bash.sock"),
                            sample_host=lambda: nullcontext([]), gateway_log_position=lambda path: None,
                            gateway_snapshot=lambda: {}, gateway_window_metrics=lambda *args: {},
                            gateway_completions=lambda *args: None, rpc_development=rpc):
            result, _ = bench.benchmark_task("pi", "program", task, run_home, None, None, True, auto_check=True)
        self.assertEqual(calls, ["program", "source", "program", "source"])
        self.assertFalse(result["passed"])
        self.assertEqual(result["metrics"]["auto_stops"], 1)
        self.assertEqual(result["metrics"]["auto_checks"], 1)


class ReleaseWiringTests(unittest.TestCase):
    def test_classic_default_uses_original_guard_and_no_auto_metrics(self):
        configuration = {"files": [], "writable": ["main.py"], "socket": None}
        source = bench.render_guard(configuration)
        self.assertNotIn("benchmark_auto_request", source)
        self.assertIs(bench.benchmark_task.__kwdefaults__["auto_check"], False)
        self.assertIs(run.measure.__kwdefaults__["auto_check"], False)

    def test_auto_is_rejected_outside_classic_dev_before_any_remote_action(self):
        with patch.object(run, "_remote") as remote:
            for harness, suite in (("classic", "smoke"), ("working", "dev")):
                with self.assertRaisesRegex(run.RunError, "classic development"):
                    run.measure("target", harness, suite, auto_check=True)
            remote.assert_not_called()

    def test_measure_passes_opt_in_and_browser_transport_context(self):
        staged = {"browser-report": {"version": "feedback-bug.seed73"}}
        remote_result = {"settings": {"auto_check": True},
                         "tasks": [{"metrics": {"auto_checks": 1, "auto_stops": 1}}]}
        with patch.multiple(run, _suite_tasks=Mock(return_value=staged), _remote=Mock(),
                            _execute=Mock(), _read_result=Mock(return_value=remote_result),
                            _read_json=Mock(), _host_preflight=Mock(), _read_artifacts=Mock()):
            with patch.object(bridge, "respond_to_check") as respond:
                run.measure("target", "adaptive", "dev", auto_check=True)
                invocation = next(call for call in run._remote.call_args_list if call.kwargs.get("progress"))
                self.assertIn("--auto-check", invocation.args[1])
                self.assertIn("--working-context adaptive-context.mjs", invocation.args[1])
                uploaded = {Path(call.args[0][2]).name for call in run._execute.call_args_list
                            if call.args[1].startswith("Uploading")}
                self.assertTrue({"bridge.py", "adaptive-context.mjs", "working-context.mjs"} <= uploaded)
                invocation.kwargs["browser_request"]("BROWSER_REQUEST example")
                line, tunnel, remote_path, seed = respond.call_args.args
                self.assertEqual((line, tunnel, seed), ("BROWSER_REQUEST example", "target", 73))
                self.assertTrue(bridge.REMOTE_PATH.fullmatch(remote_path))

    def test_measure_uploads_adaptive_with_its_classic_projection_dependency(self):
        remote_result = {"settings": {"pi_timeout_seconds": 120}, "tasks": []}
        with patch.multiple(run, _remote=Mock(), _execute=Mock(), _read_result=Mock(return_value=remote_result),
                            _read_json=Mock(), _host_preflight=Mock(), _read_artifacts=Mock()):
            run.measure("target", "adaptive", "dev", pi_timeout=120)
            invoking = next(call for call in run._remote.call_args_list if call.kwargs.get("progress"))
            self.assertIn("--working-context adaptive-context.mjs", invoking.args[1])
            self.assertIn("--pi-timeout 120", invoking.args[1])
            self.assertNotIn("--auto-check", invoking.args[1])
            uploaded = {Path(call.args[0][2]).name for call in run._execute.call_args_list
                        if call.args[1].startswith("Uploading")}
            self.assertTrue({"adaptive-context.mjs", "working-context.mjs"} <= uploaded)

    @unittest.skipUnless(shutil.which("node"), "needs Node for the Pi extension")
    def test_rendered_adaptive_guard_compiles_and_invokes_the_adaptive_projection(self):
        config = {"files": [], "writable": ["main.py"], "socket": None}
        project = Path(bench.__file__).resolve().parents[2]
        guard = bench.render_guard(config, project / "adaptive-context.mjs", "counters.json")
        self.assertNotIn('import { projectWorking as compressPhase }', guard)
        self.assertIn("function compressPhase(messages)", guard)
        self.assertIn("const next = projectAdaptive(event.messages)", guard)
        subprocess.run([shutil.which("node"), "--input-type=module", "--check"], input=guard,
                       text=True, capture_output=True, check=True)

    @unittest.skipUnless(shutil.which("node"), "needs Node for the Pi extension")
    def test_combined_guard_compiles_with_both_hooks(self):
        config = {"files": [], "writable": ["main.py"], "socket": None,
                  "auto": {"nonce": "test", "ready": "ready", "timeout": 75, "exit": 82}}
        project = Path(bench.__file__).resolve().parents[2]
        guard = bench.render_guard(config, project / "adaptive-context.mjs", "counters.json")
        self.assertIn("const next = projectAdaptive(event.messages)", guard)
        self.assertIn('await emitAuto("benchmark_auto_request", id)', guard)
        self.assertIn('import { createConnection } from "node:net"', guard)
        subprocess.run([shutil.which("node"), "--input-type=module", "--check"], input=guard,
                       text=True, capture_output=True, check=True)

    def test_bridge_uses_exact_patch_digest_seed_and_check_names(self):
        payload = b"[]"
        digest = sha256(payload).hexdigest()
        line = f"BROWSER_REQUEST {'a' * 32} {digest}"
        remote = f"/tmp/pi-qwen-context-{'b' * 32}"

        def transfer(arguments, **options):
            if arguments[1] == "cp":
                Path(arguments[-1]).write_bytes(payload)

        good = [{"name": name, "passed": True} for name in sorted(bridge.EXPECTED_CHECKS)]
        verify = Mock(return_value=good)
        with patch.object(bridge.subprocess, "run", side_effect=transfer) as calls:
            self.assertTrue(bridge.respond_to_check(line, "target", remote, 73, verify=verify))
            verify.assert_called_once_with("[]", 73)
            self.assertIn(f"printf %s {digest}", calls.call_args.args[0][-1])

            verify.reset_mock()
            self.assertFalse(bridge.respond_to_check(line + "0", "target", remote, 73, verify=verify))
            self.assertFalse(bridge.respond_to_check(line, "target", remote + "/..", 73, verify=verify))
            rejected = f"BROWSER_REQUEST {'a' * 32} {'0' * 64}"
            self.assertFalse(bridge.respond_to_check(rejected, "target", remote, 73, verify=verify))
            verify.assert_not_called()
            self.assertIn("printf %s no", calls.call_args.args[0][-1])

            verify.return_value = good[:-1]
            self.assertFalse(bridge.respond_to_check(line, "target", remote, 73, verify=verify))

    @unittest.skipUnless(os.environ.get("PI_QWEN_BROWSER_SMOKE") == "1",
                         "needs local Playwright and Chromium")
    def test_bridge_runs_actual_playwright_and_rejects_missing_features(self):
        from browser_workload import verify_patches

        payload = b"[]"
        digest = sha256(payload).hexdigest()
        line = f"BROWSER_REQUEST {'a' * 32} {digest}"
        remote = f"/tmp/pi-qwen-context-{'b' * 32}"

        def transfer(arguments, **options):
            if arguments[1] == "cp":
                Path(arguments[-1]).write_bytes(payload)

        observed = []

        def verify(payload, seed):
            observed.extend(verify_patches(payload, seed))
            return observed

        with patch.object(bridge.subprocess, "run", side_effect=transfer) as calls:
            self.assertFalse(bridge.respond_to_check(line, "target", remote, 73, verify=verify))
            self.assertIn("printf %s no", calls.call_args.args[0][-1])
        self.assertEqual({check["name"] for check in observed}, bridge.EXPECTED_CHECKS)
        self.assertEqual({check["name"] for check in observed if check["passed"]},
                         {"unknown_fragment_keeps_default", "empty_history"})


RPC_HELPER = f"""
import json
from pathlib import Path
import sys
import time
root, nonce, status = sys.argv[1:]
root = Path(root)
(root / "guard-ready").touch()
def send(kind, **fields):
    output = sys.stderr if kind.startswith("benchmark_auto_") else sys.stdout
    print(json.dumps({{"type": kind, **fields}}), file=output, flush=True)
for phase in (1, 2):
    request = json.loads(sys.stdin.readline())
    assert request["id"] == f"phase_{{phase}}"
    send("response", id=request["id"], success=True)
    send("message_end", message={{"role": "assistant", "provider": "qwen4-lan",
        "model": {bench.MODEL!r}, "stopReason": "toolUse", "usage": {{"totalTokens": 16}}}})
    if phase == 1:
        send("tool_execution_end", toolName="edit", isError=False)
    send("tool_execution_end", toolName="bash", isError=False,
         result={{"details": {{"benchmarkBash": True, "exitCode": 0}}}})
    send("benchmark_auto_request", id=phase, nonce=nonce)
    answer = root / "auto-control" / f"auto-{{phase}}.json"
    while not answer.is_file():
        time.sleep(.01)
    if json.loads(answer.read_text()):
        send("benchmark_auto_accepted", id=phase, nonce=nonce)
        sys.exit(int(status))
    send("agent_end")
raise SystemExit(1)
"""


NODE_DRIVER = """
import { createInterface } from 'node:readline';
const hooks = new Map();
let shell;
extension({
  on(name, callback) { hooks.set(name, callback); },
  registerTool(tool) { shell = tool; },
  getThinkingLevel() { return 'low'; },
  getActiveTools() { return ['bash']; },
});
await hooks.get('session_start')();
const send = (type, fields = {}) => console.log(JSON.stringify({ type, ...fields }));
for await (const line of createInterface({ input: process.stdin })) {
  const { id } = JSON.parse(line);
  send('response', { id, success: true });
  await hooks.get('before_agent_start')();
  await hooks.get('context')();
  if (id === 'phase_1') {
    await hooks.get('tool_result')({ toolName: 'edit', input: { path: 'main.py' }, isError: false });
    send('tool_execution_end', { toolName: 'edit', isError: false });
  }
  const result = await shell.execute('shell', { command: 'printf done' });
  await hooks.get('tool_result')({ toolName: 'bash', ...result });
  send('tool_execution_end', { toolName: 'bash', isError: result.isError, result });
  await hooks.get('context')();
  if (id === 'phase_2') throw new Error('Unexpected next generation');
  send('agent_end');
}
"""


if __name__ == "__main__":
    unittest.main()
