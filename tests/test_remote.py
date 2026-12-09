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

    def run_client(self, values=None, flags=None, network_allowed=True):
        env = dict(PATH=os.environ.get("PATH", ""), PI_QWEN4_SERVER="http://127.0.0.1:8787",
                   PI_QWEN4_API_KEY="remote-env-test-token")
        env.update(values or {})
        state = dict(context=262144, memory="26G")
        with patch.dict(os.environ, env, clear=True), \
                patch.object(sys, "argv", ["pi-qwen4-remote", *(flags or [])]), \
                patch.object(remote.Path, "home", return_value=self.root), \
                patch.object(remote.local, "ISOLATED_PI", self.pi), \
                patch.object(remote.local, "STATE", self.root / "state"), \
                patch.object(remote.local, "pi_profile", return_value=self.root / "profile"), \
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
