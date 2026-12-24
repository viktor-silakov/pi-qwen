"""Verify client environment defaults at the Pi launch and server API boundary."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
loader = importlib.machinery.SourceFileLoader("remote_client", str(ROOT / "pi-qwen4-remote"))
spec = importlib.util.spec_from_loader(loader.name, loader)
remote = importlib.util.module_from_spec(spec)
loader.exec_module(remote)


class RemoteEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.pi = self.root / "pi"
        self.pi.write_text("#!/bin/sh\n")
        self.pi.chmod(0o755)
        agents = self.root / ".agents"
        (agents / "skills").mkdir(parents=True)
        (agents / "AGENTS.md").write_text("Test global rules\n")

    def tearDown(self):
        self.temp.cleanup()

    def run_client(self, values=None, flags=None, network_allowed=True, state=None):
        env = dict(PATH=os.environ.get("PATH", ""), PI_QWEN4_SERVER="http://127.0.0.1:8787",
                   PI_QWEN4_API_KEY="remote-env-test-token")
        env.update(values or {})
        state = state or dict(context=262144, memory="26G")
        with patch.dict(os.environ, env, clear=True), \
                patch.object(sys, "argv", ["pi-qwen4-remote", *(flags or [])]), \
                patch.object(remote.Path, "home", return_value=self.root), \
                patch.object(remote.local, "ISOLATED_PI", self.pi), \
                patch.object(remote.local, "STATE", self.root / "state"), \
                patch.object(remote.local, "pi_profile", return_value=self.root / "profile"), \
                patch.object(remote.local, "prepare_packages"), \
                patch.object(remote, "request_json", return_value=state,
                             side_effect=None if network_allowed else AssertionError("Unexpected network request")) as request, \
                patch.object(remote.os, "execve") as execute:
            remote.main()
            return execute.call_args, request.call_args_list

    def test_all_environment_defaults_reach_server_and_pi(self):
        call, requests = self.run_client({
            "PI_QWEN4_CONTEXT": "128k", "PI_QWEN4_MEMORY": "24g", "PI_QWEN4_EFFORT": "medium",
            "PI_QWEN4_MAX_TOKENS": "8k", "PI_QWEN4_TEMPERATURE": "0.3", "PI_QWEN4_TOP_P": "0.9",
            "PI_QWEN4_TOP_K": "40", "PI_QWEN4_SEED": "42", "PI_QWEN4_REPEAT_PENALTY": "1.05",
            "PI_QWEN4_SYSTEM_AGENTS": "yes",
        })
        argv, env = call.args[1:]
        config = json.loads(env["PI_QWEN4_CONFIG"])
        self.assertEqual((config["context"], config["memory"], config["maxTokens"]), (131072, "24G", 8192))
        self.assertEqual(config["sampling"], dict(temperature=0.3, top_p=0.9, top_k=40, seed=42, repetition_penalty=1.05))
        self.assertEqual(argv[argv.index("--thinking") + 1], "medium")
        self.assertIn("--append-system-prompt", argv)
        self.assertIn("--skill", argv)
        self.assertEqual(requests[-1].args[-1], dict(context=131072, memory="24G"))

    def test_server_vision_turns_on_images_in_pi(self):
        call, _ = self.run_client(state=dict(context=262144, memory="26G", vision=True))
        self.assertTrue(json.loads(call.args[2]["PI_QWEN4_CONFIG"])["vision"])
        call, _ = self.run_client()
        self.assertFalse(json.loads(call.args[2]["PI_QWEN4_CONFIG"])["vision"])

    def test_cli_overrides_even_invalid_environment_defaults(self):
        values = {"PI_QWEN4_" + name: "invalid" for name in (
            "CONTEXT", "MEMORY", "EFFORT", "MAX_TOKENS", "TEMPERATURE", "TOP_P", "TOP_K", "SEED",
            "REPEAT_PENALTY", "SYSTEM_AGENTS")}
        call, _ = self.run_client(values, ["--context", "64k", "--memory", "25G", "--effort", "off",
            "--max-tokens", "4k", "--temperature", "0.2", "--top-p", "0.8", "--top-k", "20",
            "--seed", "7", "--repeat-penalty", "1.1", "--no-system-agents"])
        argv, env = call.args[1:]
        config = json.loads(env["PI_QWEN4_CONFIG"])
        self.assertEqual((config["context"], config["memory"], config["maxTokens"]), (65536, "25G", 4096))
        self.assertEqual(config["sampling"], dict(temperature=0.2, top_p=0.8, top_k=20, seed=7, repetition_penalty=1.1))
        self.assertEqual(argv[argv.index("--thinking") + 1], "off")
        self.assertNotIn("--append-system-prompt", argv)

    def test_absent_or_empty_defaults_preserve_server_capacity(self):
        call, _ = self.run_client({"PI_QWEN4_CONTEXT": "", "PI_QWEN4_EFFORT": "  "})
        config = json.loads(call.args[2]["PI_QWEN4_CONFIG"])
        self.assertEqual((config["context"], config["memory"]), (262144, "26G"))
        self.assertEqual(config["sampling"], {})
        self.assertEqual(call.args[1][call.args[1].index("--thinking") + 1], "low")

    def test_invalid_defaults_fail_before_any_network_request(self):
        for name, value in (("CONTEXT", "oops"), ("CONTEXT", "1k"), ("MEMORY", "invalid"),
                ("EFFORT", "turbo"), ("TEMPERATURE", "nan"), ("TOP_P", "0"), ("TOP_K", "1.5"),
                ("MAX_TOKENS", "oops"), ("SYSTEM_AGENTS", "maybe")):
            with self.subTest(name=name, value=value):
                with self.assertRaises((SystemExit, ValueError)):
                    self.run_client({"PI_QWEN4_" + name: value}, network_allowed=False)


class RemoteVstermTests(unittest.TestCase):
    """--vsterm opens a vsterm forward, points the client at it and closes it after Pi."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.pi = self.root / "pi"
        self.pi.write_text('#!/bin/sh\nprintf %s "$PI_QWEN4_CONFIG" > "$PI_TEST_OUT"\nexit 3\n')
        self.pi.chmod(0o755)

    def tearDown(self):
        self.temp.cleanup()

    def fake_vsterm(self, body):
        script = self.bin / "vsterm"
        script.write_text("#!/bin/sh\n" + body)
        script.chmod(0o755)

    def run_client(self, flags, values=None, state=None, error=None):
        env = dict(PATH=f"{self.bin}:/usr/bin:/bin", PI_QWEN4_API_KEY="remote-env-test-token",
                   PI_TEST_OUT=str(self.root / "pi-config"), PI_TEST_ROOT=str(self.root))
        env.update(values or {})
        with patch.dict(os.environ, env, clear=True), \
                patch.object(sys, "argv", ["pi-qwen4-remote", *flags]), \
                patch.object(remote.Path, "home", return_value=self.root), \
                patch.object(remote.local, "ISOLATED_PI", self.pi), \
                patch.object(remote.local, "STATE", self.root / "state"), \
                patch.object(remote.local, "pi_profile", return_value=self.root / "profile"), \
                patch.object(remote.local, "prepare_packages"), \
                patch.object(remote.signal, "signal"), \
                patch.object(remote, "request_json", return_value=state or dict(context=262144, memory="26G"),
                             side_effect=error) as request:
            return remote.main(), request.call_args_list

    def forward_pid(self):
        return int((self.root / "forward.pid").read_text())

    def test_pi_runs_through_the_forward_and_the_forward_closes_after_it(self):
        self.fake_vsterm('echo "$@" > "$PI_TEST_ROOT/forward.args"\necho $$ > "$PI_TEST_ROOT/forward.pid"\n'
                         'echo "Press Ctrl+C to stop." >&2\nexec sleep 60\n')
        code, requests = self.run_client(["--vsterm", "gpu-mac"])
        self.assertEqual(code, 3)
        args = (self.root / "forward.args").read_text().split()
        self.assertEqual(args[:2], ["forward", "gpu-mac"])
        port, host, remote_port = args[2].split(":")
        self.assertEqual((host, remote_port), ("127.0.0.1", "8787"))
        endpoint = f"http://127.0.0.1:{port}"
        self.assertTrue(all(call.args[0] == endpoint for call in requests))
        self.assertEqual(json.loads((self.root / "pi-config").read_text())["endpoint"], endpoint)
        with self.assertRaises(ProcessLookupError):
            os.kill(self.forward_pid(), 0)
        self.assertEqual(list((self.root / "state").glob("vsterm-forward-*.log")), [])

    def test_environment_tunnel_and_server_address_on_the_tunnel_machine(self):
        self.fake_vsterm('echo "$@" > "$PI_TEST_ROOT/forward.args"\necho "Press Ctrl+C to stop." >&2\nexec sleep 60\n')
        self.run_client(["--status"], {"PI_QWEN4_VSTERM": "devbox", "PI_QWEN4_SERVER": "http://198.51.100.5:9000"})
        args = (self.root / "forward.args").read_text().split()
        self.assertEqual(args[1], "devbox")
        self.assertTrue(args[2].endswith(":198.51.100.5:9000"))

    def test_no_vsterm_overrides_the_environment(self):
        self.fake_vsterm("exit 9\n")
        _, requests = self.run_client(["--no-vsterm", "--status"],
                                      {"PI_QWEN4_VSTERM": "gpu-mac", "PI_QWEN4_SERVER": "http://192.0.2.5:8787"})
        self.assertEqual(requests[0].args[0], "http://192.0.2.5:8787")

    def test_pause_posts_to_the_server_and_starts_no_agent(self):
        self.fake_vsterm("exit 9\n")
        code, requests = self.run_client(["--no-vsterm", "--pause"], {"PI_QWEN4_SERVER": "http://192.0.2.5:8787"},
                                         state=dict(paused=True, ready=False))
        self.assertIsNone(code)
        self.assertEqual([call.args[1:] for call in requests], [("/pause", "remote-env-test-token", {})])
        self.assertFalse((self.root / "pi-config").exists())

    def test_failed_forward_reports_vsterm_error_before_any_request(self):
        self.fake_vsterm('echo "Error: Not signed in. Run vsterm login first" >&2\nexit 1\n')
        with self.assertRaisesRegex(RuntimeError, "Not signed in"):
            self.run_client(["--vsterm", "gpu-mac", "--status"], error=AssertionError("Unexpected network request"))

    def test_stopped_server_is_named_and_forward_closed(self):
        self.fake_vsterm('echo $$ > "$PI_TEST_ROOT/forward.pid"\necho "Press Ctrl+C to stop." >&2\n'
                         'echo "! localhost:1 -> gpu-mac:127.0.0.1:8787: Unable to open TCP destination" >&2\nexec sleep 60\n')
        with self.assertRaisesRegex(RuntimeError, "nothing answers at gpu-mac:127.0.0.1:8787"):
            self.run_client(["--vsterm", "gpu-mac", "--status"], error=ConnectionResetError(54, "reset"))
        with self.assertRaises(ProcessLookupError):
            os.kill(self.forward_pid(), 0)

    def test_invalid_tunnel_and_https_fail_early(self):
        for flags in (["--vsterm", "gpu-mac;rm"], ["--vsterm", "gpu-mac", "--server", "https://127.0.0.1:8787"]):
            with self.subTest(flags=flags), self.assertRaises(SystemExit):
                self.run_client([*flags, "--status"], error=AssertionError("Unexpected network request"))


class AgyClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.agy = self.root / "agy"
        self.agy.write_text("#!/bin/sh\n")
        self.agy.chmod(0o755)

    def tearDown(self):
        self.temp.cleanup()

    def run_agy(self, values=None, flags=None):
        env = dict(PATH="", PI_QWEN4_SERVER="http://127.0.0.1:8787", PI_QWEN4_API_KEY="remote-env-test-token",
                   PI_QWEN4_AGY=str(self.agy), GOOGLE_API_KEY="real-key")
        env.update(values or {})
        seen = {}

        def child(argv, child_env):
            seen.update(argv=argv, env=child_env)
            # The adapter answers while agy runs.
            with urlopen(child_env["GOOGLE_GEMINI_BASE_URL"] + "/v1beta/models/qwen4", timeout=5) as response:
                seen["model"] = json.load(response)
            return 0

        with patch.dict(os.environ, env, clear=True), \
                patch.object(sys, "argv", ["pi-qwen4-remote", *(flags or [])]), \
                patch.object(remote.local, "ISOLATED_PI", self.root / "missing-pi"), \
                patch.object(remote, "request_json", return_value=dict(context=262144, memory="26G")) as request, \
                patch.object(remote, "run_child", side_effect=child), \
                patch.object(remote.os, "execve", side_effect=AssertionError("agy must run as a child")):
            code = remote.main()
        return code, seen, request.call_args_list

    def test_agy_runs_on_the_local_gemini_adapter_without_pi(self):
        code, seen, requests = self.run_agy(flags=["--client", "agy", "--", "-p", "hi"])
        argv, env = seen["argv"], seen["env"]
        self.assertEqual(code, 0)
        self.assertEqual(argv[0], str(self.agy))
        self.assertEqual(argv[1:], ["--settings", '{"modelProvider": "gemini"}', "--model", "gemini-api://qwen4", "-p", "hi"])
        self.assertTrue(env["GOOGLE_GEMINI_BASE_URL"].startswith("http://127.0.0.1:"))
        self.assertEqual(env["GEMINI_API_KEY"], "pi-qwen4")
        self.assertNotIn("GOOGLE_API_KEY", env)
        self.assertEqual(seen["model"]["inputTokenLimit"], 262144)
        self.assertEqual(requests[-1].args[1:], ("/configure", "remote-env-test-token", {"context": 262144, "memory": "26G"}))

    def test_client_comes_from_the_environment_and_is_validated(self):
        code, seen, _ = self.run_agy({"PI_QWEN4_CLIENT": "AGY"})
        self.assertEqual(seen["argv"][0], str(self.agy))
        with self.assertRaises(SystemExit):
            self.run_agy(flags=["--client", "codex"])

