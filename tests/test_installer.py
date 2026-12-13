"""Install/update the actual client shim in isolation without downloading Pi."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from qwen4_server import Engine, Gateway
FILES = ("pi-qwen4-remote", "pi-qwen4", "qwen4_common.py", "qwen4_gemini.py", "qwen4-provider.ts")


@unittest.skipUnless(shutil.which("node") and shutil.which("npm"), "installer requires Node and npm")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="pi-remote-test-")
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        for name in FILES:
            shutil.copy2(ROOT / name, self.source / name)
        self.prefix = self.root / "client with spaces"
        self.bin_dir = self.root / "commands with spaces"
        self.pi = self.root / "private pi"
        (self.pi / "bin").mkdir(parents=True)
        stub = self.pi / "bin/pi"
        stub.write_text('#!/bin/sh\nif [ "$1" = "--version" ]; then echo 0.84.2; else exit 99; fi\n')
        stub.chmod(0o755)

    def tearDown(self):
        self.temp.cleanup()

    def install(self):
        return subprocess.run([
            "bash", str(ROOT / "install-remote.sh"), "--source-dir", str(self.source),
            "--prefix", str(self.prefix), "--bin-dir", str(self.bin_dir), "--pi-prefix", str(self.pi),
        ], capture_output=True, text=True, timeout=30)

    def test_install_help_and_update_keep_state(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        first = (self.prefix / "current").resolve()
        help_result = subprocess.run([str(self.bin_dir / "pi-qwen4-remote"), "--help"], capture_output=True, text=True)
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("--server", help_result.stdout)
        state = self.prefix / "state/pi/sessions"
        state.mkdir(parents=True)
        session = state / "preserved.jsonl"
        session.write_text('test session\n')
        with (self.source / "qwen4_common.py").open("a") as stream:
            stream.write('\n# Updated client release\n')
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(first, (self.prefix / "current").resolve())
        self.assertEqual(session.read_text(), 'test session\n')
        self.assertEqual(json.loads((self.prefix / "install.json").read_text())["pi_version"], "0.84.2")
        shim = (self.bin_dir / "pi-qwen4-remote").read_text()
        self.assertIn(str(self.pi / "bin/pi"), shim)
        self.assertIn(str(self.prefix / "state"), shim)

    def test_invalid_update_does_not_replace_working_installation(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        previous = (self.prefix / "current").resolve()
        command = (self.bin_dir / "pi-qwen4-remote").read_bytes()
        (self.source / "qwen4_common.py").write_text('not valid Python :\n')
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(previous, (self.prefix / "current").resolve())
        self.assertEqual(command, (self.bin_dir / "pi-qwen4-remote").read_bytes())

    def test_installed_command_creates_profile_in_persistent_state_directory(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        stub = self.pi / "bin/pi"
        stub.write_text('#!/bin/sh\nif [ "$1" = "--version" ]; then echo 0.84.2; else\n'
                        'exec python3 -c \'import os; print(os.environ["PI_CODING_AGENT_DIR"])\'\nfi\n')

        class Process:
            def poll(self): return None

        @contextmanager
        def factory(*_args):
            yield "http://127.0.0.1:1", Process()

        engine = Engine(8192, "26G", 1048576, "26G", factory, idle_timeout=0)
        token = "installer-test-token-123456789"
        gateway = Gateway(("127.0.0.1", 0), engine, token)
        thread = threading.Thread(target=gateway.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            result = subprocess.run([str(self.bin_dir / "pi-qwen4-remote"),
                "--server", f"http://127.0.0.1:{gateway.server_port}", "--", "--no-session", "-p", "hello"],
                capture_output=True, text=True, timeout=10,
                env=dict(os.environ, PI_QWEN4_API_KEY=token))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(Path(result.stdout.strip()), (self.prefix / "state/pi").resolve())
            self.assertTrue((self.prefix / "state/pi/settings.json").is_file())
            self.assertTrue((self.prefix / "state/lifecycle.lock").is_file())
        finally:
            gateway.shutdown(); gateway.server_close(); thread.join(5); engine.stop()
