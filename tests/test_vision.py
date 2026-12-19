"""Verify the vision tower install: a byte range of one shard, pinned digests, and the Splash switch."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import qwen4_vision as vision  # noqa: E402
from qwen4_common import local  # noqa: E402


def safetensors(tensors):
    """A safetensors file of name -> bytes, in order."""
    header, offset = {}, 0
    for name, data in tensors.items():
        header[name] = {"dtype": "BF16", "shape": [len(data) // 2], "data_offsets": [offset, offset + len(data)]}
        offset += len(data)
    encoded = json.dumps(header).encode()
    return struct.pack("<Q", len(encoded)) + encoded + b"".join(tensors.values())


class Files(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        data = self.server.files.get(self.path.rsplit("/", 1)[-1])
        if data is None:
            self.send_error(404)
            return
        status = 200
        if "Range" in self.headers:
            start, end = (int(value) for value in self.headers["Range"].split("=")[1].split("-"))
            data, status = data[start:end + 1], 206
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class VisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.target = self.home / local.SPLASH_TARGET_NAME
        self.target.mkdir()
        (self.target / "config.json").write_text("{}")
        self.index = {"metadata": {}, "weight_map": {"model.layers.0.w": "model-00001.safetensors"}}
        (self.target / vision.INDEX).write_text(json.dumps(self.index))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Files)
        self.server.files = {
            vision.SHARD: safetensors({"model.layers.9.w": b"ab" * 4, "model.visual.a": b"cd" * 3,
                                       "model.visual.b": b"ef" * 2, "model.layers.10.w": b"gh"}),
            **{name: f'{{"name": "{name}"}}'.encode() for name in vision.CONFIGS},
        }
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}/"
        expected_tower = self.expected_tower()
        self.patches = [
            patch.object(vision, "TOWER_SHA256", hashlib.sha256(expected_tower).hexdigest()),
            patch.object(vision, "CONFIGS", {name: hashlib.sha256(data).hexdigest()
                                             for name, data in self.server.files.items() if name in vision.CONFIGS}),
            patch.object(vision, "HTTP", local.HTTP),
            patch.object(local, "SPLASH_HOME", self.home),
            patch.dict(os.environ, {"PI_QWEN4_VISION": ""}),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.server.shutdown()
        self.server.server_close()
        self.temp.cleanup()

    def expected_tower(self):
        header = {"model.visual.a": {"dtype": "BF16", "shape": [3], "data_offsets": [0, 6]},
                  "model.visual.b": {"dtype": "BF16", "shape": [2], "data_offsets": [6, 10]},
                  "__metadata__": {"format": "pt"}}
        encoded = json.dumps(header, separators=(",", ":")).encode()
        encoded += b" " * (-len(encoded) % 8)
        return struct.pack("<Q", len(encoded)) + encoded + b"cd" * 3 + b"ef" * 2

    def install(self):
        vision.install(self.target, base=self.base, shard_url=self.base + vision.SHARD)

    def test_install_downloads_only_the_tower_and_switches_splash_to_images(self):
        self.assertFalse(local.splash_vision())
        self.install()
        self.assertEqual((self.target / vision.TOWER).read_bytes(), self.expected_tower())
        weights = json.loads((self.target / vision.INDEX).read_text())["weight_map"]
        self.assertEqual(weights["model.visual.a"], vision.TOWER)
        self.assertEqual(weights["model.layers.0.w"], "model-00001.safetensors")
        self.assertEqual(json.loads((self.target / vision.TEXT_INDEX).read_text()), self.index)
        self.assertTrue(local.splash_vision())
        with patch.dict(os.environ, {"PI_QWEN4_VISION": "0"}):
            self.assertFalse(local.splash_vision())

    def test_install_again_reuses_the_tower_and_remove_restores_text_only(self):
        self.install()
        self.server.files.pop(vision.SHARD)
        self.install()
        vision.remove(self.target)
        self.assertEqual(json.loads((self.target / vision.INDEX).read_text()), self.index)
        self.assertFalse((self.target / vision.TOWER).exists())
        self.assertFalse(local.splash_vision())

    def test_a_wrong_digest_leaves_the_target_text_only(self):
        with patch.object(vision, "TOWER_SHA256", "0" * 64), self.assertRaisesRegex(RuntimeError, "pinned digest"):
            self.install()
        self.assertEqual(sorted(path.name for path in self.target.glob("model*")), ["model.safetensors.index.json"])
        self.assertFalse(local.splash_vision())

    def test_a_shard_that_mixes_other_tensors_into_the_span_is_refused(self):
        self.server.files[vision.SHARD] = safetensors({"model.visual.a": b"cd", "model.layers.1.w": b"ab", "model.visual.b": b"ef"})
        with self.assertRaisesRegex(RuntimeError, "mixes other tensors"):
            self.install()

    def test_upstream_shards_with_their_own_tower_only_need_the_processor_files(self):
        self.index["weight_map"]["model.visual.a"] = "model-00006-of-00011.safetensors"
        (self.target / vision.INDEX).write_text(json.dumps(self.index))
        self.server.files.pop(vision.SHARD)
        self.install()
        self.assertFalse((self.target / vision.TOWER).exists())
        self.assertTrue(local.splash_vision())

    def test_splash_command_drops_language_only_with_a_tower(self):
        package = self.home / local.SPLASH_PACKAGE_NAME
        for path in (package / "python/bin/python3", package / "install/launcher.py", self.home / "qwen4-draft/model.safetensors"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        self.assertIn("--language-only", local.splash_command(8192, "26G"))
        self.install()
        self.assertNotIn("--language-only", local.splash_command(8192, "26G"))

    def test_splash_command_takes_the_kv_format_from_the_environment(self):
        package = self.home / local.SPLASH_PACKAGE_NAME
        for path in (package / "python/bin/python3", package / "install/launcher.py", self.home / "qwen4-draft/model.safetensors"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        self.install()
        command = local.splash_command(8192, "26G")
        self.assertEqual(command[command.index("--kv-format") + 1], "int8")
        with patch.dict(os.environ, {"PI_QWEN4_SPLASH_KV": "NVFP4"}):
            command = local.splash_command(8192, "26G")
        self.assertEqual(command[command.index("--kv-format") + 1], "nvfp4")
        with patch.dict(os.environ, {"PI_QWEN4_SPLASH_KV": "fp8"}), self.assertRaises(RuntimeError):
            local.splash_command(8192, "26G")


if __name__ == "__main__":
    unittest.main()
