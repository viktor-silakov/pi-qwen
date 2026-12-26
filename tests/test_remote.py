"""Verify client environment defaults at the Pi launch and server API boundary."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from qwen4_server import Engine, Gateway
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
        self.assertTrue(config["warmup"])
        self.assertEqual([c.args[1:] for c in requests], [("/status", "remote-env-test-token")])

    def test_configure_only_applies_settings_synchronously(self):
        call, requests = self.run_client(
            {"PI_QWEN4_CONTEXT": "128k", "PI_QWEN4_MEMORY": "24g"},
            flags=["--configure-only"],
        )
        self.assertIsNone(call)
        self.assertEqual(
            [c.args[1:] for c in requests],
            [("/status", "remote-env-test-token"),
             ("/configure", "remote-env-test-token", dict(context=131072, memory="24G"))],
        )

    def test_status_limits_reject_oversized_capacity_before_launching_pi(self):
        state = dict(context=262144, memory="26G", context_limit=262144, memory_limit="26G")
        with self.assertRaisesRegex(RuntimeError, "context exceeds the server limit of 262144"):
            self.run_client(flags=["--context", "512k"], state=state)
        with self.assertRaisesRegex(RuntimeError, "memory exceeds the server's --memory-limit"):
            self.run_client(flags=["--memory", "32G"], state=state)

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


@unittest.skipUnless(remote.local.ISOLATED_PI.is_file() and os.access(remote.local.ISOLATED_PI, os.X_OK),
                     "requires isolated Pi")
class ProviderWarmupTests(unittest.TestCase):
    """Verify qwen4-provider.ts background warmup, fallback, and prompt-time cancellation."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _run_pi_rpc(self, endpoint, config_overrides=None, on_ready=None):
        config = dict(
            endpoint=endpoint, variant="local/qwen4", model="qwen4:35b-a3b-nvfp4",
            provider="qwen4-lan", context=16384, maxTokens=4096, backend="splash",
            sampling={}, remote=True, memory="24G", warmup=True, vision=False,
        )
        if config_overrides:
            config.update(config_overrides)
        env = dict(
            os.environ,
            PI_CODING_AGENT_DIR=str(self.root / "agent"),
            PI_OFFLINE="1",
            PI_TELEMETRY="0",
            PI_QWEN4_API_KEY="provider-warmup-token-1234567890",
            PI_QWEN4_CONFIG=json.dumps(config),
        )
        proc = subprocess.Popen(
            [str(remote.local.ISOLATED_PI), "--mode", "rpc", "--no-session",
             "-e", str(ROOT / "qwen4-provider.ts"), "--provider", "qwen4-lan",
             "--model", "qwen4:35b-a3b-nvfp4"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, text=True,
        )
        chunks = []
        reader = threading.Thread(target=lambda: chunks.append(proc.stdout.read()), daemon=True)
        reader.start()
        try:
            if on_ready:
                on_ready(proc)
            proc.stdin.close()
            reader.join(timeout=15)
            err = proc.stderr.read()
            proc.stdout.close()
            proc.stderr.close()
            proc.wait(timeout=15)
            return proc.returncode, "".join(chunks), err
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_session_start_warms_paused_gateway_without_forwarding(self):
        upstream_payloads = []

        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                upstream_payloads.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"choices":[{"message":{"content":"OK"}}]}')

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        starts = []

        class Proc:
            def poll(self):
                return None

        @contextmanager
        def factory(context, memory):
            starts.append((context, memory))
            yield f"http://127.0.0.1:{upstream.server_port}", Proc()

        engine = Engine(8192, "26G", 1048576, "26G", factory)
        gateway = Gateway(("127.0.0.1", 0), engine, "provider-warmup-token-1234567890")
        threads = [threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
                   for s in (upstream, gateway)]
        for t in threads:
            t.start()
        try:
            def wait_for_warm(_proc):
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if engine.status()["ready"]:
                        return
                    time.sleep(0.05)
                self.fail("Warmup did not wake the paused gateway in time")

            rc, _, err = self._run_pi_rpc(f"http://127.0.0.1:{gateway.server_port}", on_ready=wait_for_warm)
            self.assertEqual(rc, 0, err)
            self.assertEqual(starts, [(16384, "24G")])
            self.assertEqual(upstream_payloads, [])
        finally:
            gateway.shutdown()
            gateway.server_close()
            upstream.shutdown()
            upstream.server_close()
            engine.stop()
            for t in threads:
                t.join(5)

    def test_legacy_gateway_fallback_and_prompt_cancels_inflight_warmup(self):
        events = []
        warmup_started = threading.Event()
        release_warmup = threading.Event()
        prompt_seen = threading.Event()
        mode = {"legacy": True}

        class MockServer(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                events.append((self.path, body))
                if self.path == "/v1/chat/completions" and body.get("pi_qwen4", {}).get("warmup_prefix"):
                    if mode["legacy"]:
                        msg = b'{"error":{"message":"Configuration accepts only context and memory"}}'
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(msg)))
                        self.end_headers()
                        self.wfile.write(msg)
                        return
                    warmup_started.set()
                    release_warmup.wait(5)
                    return
                if self.path == "/configure":
                    resp = json.dumps({"context": body["context"], "memory": body["memory"], "ready": True}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                    return
                if self.path == "/v1/chat/completions":
                    prompt_seen.set()
                    sse = (b'data: {"id":"1","choices":[{"index":0,"delta":{"content":"OK"}}]}\n\n'
                           b'data: {"id":"1","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
                           b'data: [DONE]\n\n')
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(sse)

        server = ThreadingHTTPServer(("127.0.0.1", 0), MockServer)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            # 1) Legacy server returns 400 -> provider falls back to POST /configure.
            def wait_for_configure(_proc):
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if any(path == "/configure" for path, _ in events):
                        return
                    time.sleep(0.05)
                self.fail("Provider did not fall back to /configure")

            rc, _, err = self._run_pi_rpc(f"http://127.0.0.1:{server.server_port}", on_ready=wait_for_configure)
            self.assertEqual(rc, 0, err)
            configure_calls = [b for path, b in events if path == "/configure"]
            self.assertEqual(configure_calls, [{"context": 16384, "memory": "24G"}])

            # 2) Submitting a real prompt aborts an in-flight warmup immediately.
            events.clear()
            mode["legacy"] = False

            def interrupt_warmup(proc):
                self.assertTrue(warmup_started.wait(10), "Warmup request never arrived")
                proc.stdin.write(json.dumps({"type": "prompt", "message": "Say OK"}) + "\n")
                proc.stdin.flush()
                self.assertTrue(prompt_seen.wait(10), "Real prompt did not arrive while warmup was blocked")

            rc, _, err = self._run_pi_rpc(f"http://127.0.0.1:{server.server_port}", on_ready=interrupt_warmup)
            self.assertEqual(rc, 0, err)
        finally:
            release_warmup.set()
            server.shutdown()
            server.server_close()
            thread.join(5)

