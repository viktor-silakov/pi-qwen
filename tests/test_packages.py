"""Verify that launchers install the bundled Pi packages once per profile."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from qwen4_common import local  # noqa: E402


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.profile = self.root / "profile"
        self.profile.mkdir()
        self.log = self.root / "calls.log"
        self.pi = self.root / "pi"
        self.pi.write_text('#!/bin/sh\nprintf "%s %s %s\\n" "$1" "$2" "$PI_CODING_AGENT_DIR" >> "' + str(self.log) + '"\n'
                           'case "$2" in *broken*) echo "npm error 404" >&2; exit 1;; esac\n')
        self.pi.chmod(0o755)
        self.patches = [patch.object(local, "LOCK", self.root / "lifecycle.lock"),
                        patch.object(local, "PI_PACKAGES", ("npm:one@1.0.0", "git:github.com/u/two@abc"))]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.temp.cleanup()

    def prepare(self, **env):
        with patch.dict(os.environ, {"PI_OFFLINE": "1", **env}):
            local.prepare_packages(str(self.pi), self.profile, "qwen4-lan")

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_installs_once_into_the_profile_and_points_ysk_at_the_local_model(self):
        self.prepare()
        self.prepare()
        self.assertEqual(self.calls(), [f"install npm:one@1.0.0 {self.profile}", f"install git:github.com/u/two@abc {self.profile}"])
        briefing = json.loads((self.profile / "you-should-know.json").read_text())
        self.assertEqual(briefing, {"rankModel": "qwen4-lan/" + local.MODEL, "chatModel": "qwen4-lan/" + local.MODEL})

    def test_a_removed_package_stays_removed_and_existing_ysk_settings_stay(self):
        (self.profile / "you-should-know.json").write_text('{"rankModel": "x/y", "chatModel": "x/y"}\n')
        (self.profile / "pi-qwen4-packages.json").write_text(json.dumps(["npm:one@1.0.0", "git:github.com/u/two@abc"]))
        self.prepare()
        self.assertEqual(self.calls(), [])
        self.assertIn("x/y", (self.profile / "you-should-know.json").read_text())

    def test_a_new_pin_replaces_the_old_one(self):
        (self.profile / "pi-qwen4-packages.json").write_text(json.dumps(["npm:one@0.9.0", "git:github.com/u/two@abc", "npm:gone@1"]))
        self.prepare()
        self.assertEqual(self.calls(), [f"remove npm:one@0.9.0 {self.profile}", f"install npm:one@1.0.0 {self.profile}"])
        self.assertEqual(json.loads((self.profile / "pi-qwen4-packages.json").read_text()),
                         ["git:github.com/u/two@abc", "npm:one@1.0.0"])

    def test_a_failed_install_does_not_block_the_launch_and_is_retried(self):
        with patch.object(local, "PI_PACKAGES", ("npm:broken@1", "npm:one@1.0.0")):
            self.prepare()
            self.prepare()
        self.assertEqual([line.split()[1] for line in self.calls()], ["npm:broken@1", "npm:one@1.0.0", "npm:broken@1"])

    def test_opt_out_skips_installs(self):
        self.prepare(PI_QWEN4_PACKAGES="0")
        self.assertEqual(self.calls(), [])
        self.assertTrue((self.profile / "you-should-know.json").is_file())

    def test_package_names_drop_versions_and_refs(self):
        self.assertEqual(local.package_name("npm:@a/b@1.2.3"), "npm:@a/b")
        self.assertEqual(local.package_name("npm:plain"), "npm:plain")
        self.assertEqual(local.package_name("git:github.com/u/r@abc"), "git:github.com/u/r")


if __name__ == "__main__":
    unittest.main()
