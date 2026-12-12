"""The sensitive data check blocks and replaces hosts, users, real addresses and paths."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "scripts" / "check-sensitive"
# Built from parts so this file itself passes the check.
PRIVATE_IP = "192.168." + "7.23"
HOME_PATH = "/Us" + "ers/alice/work"
MAIL = "alice" + "@corp-mail.com"
HOST = "studio" + ".local"


class SensitiveCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name) / "repo"
        self.env = dict(os.environ, HOME=self.temp.name, XDG_CONFIG_HOME=str(Path(self.temp.name) / "config"),
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        self.git("init", "-q", str(self.repo), cwd=self.temp.name)
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "1+test@users.noreply.github.com")

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def check(self, *args, stdin=""):
        return subprocess.run(["python3", str(CHECK), *args], cwd=self.repo, env=self.env, input=stdin,
                              capture_output=True, text=True)

    def stage(self, name, text):
        (self.repo / name).write_text(text)
        self.git("add", name)

    def test_placeholders_and_tool_paths_pass(self):
        self.stage("ok.md", "http://127.0.0.1:8787 http://192.0.2.10:8787 0.0.0.0 ~/.local/bin $HOME/.config\n"
                            "remote.local.STATE git@github.com:o/r.git 1+me@users.noreply.github.com v1.2.3\n")
        self.assertEqual(self.check("--staged").returncode, 0)

    def test_staged_values_are_reported(self):
        self.stage("bad.md", f"{PRIVATE_IP}\n{HOME_PATH}\n{MAIL}\nssh user@{HOST}\n")
        result = self.check("--staged")
        self.assertEqual(result.returncode, 1)
        for text in ("bad.md:1: IP address", "bad.md:2: personal path", "bad.md:3: e-mail", "bad.md:4: host name"):
            self.assertIn(text, result.stderr)

    def test_fix_replaces_and_restages_but_still_blocks_what_it_cannot_fix(self):
        self.stage("bad.md", f"server {PRIVATE_IP}:8787\ncd {HOME_PATH}\n")
        self.assertEqual(self.check("--staged", "--fix").returncode, 0)
        self.assertEqual(self.git("show", ":bad.md"), "server 192.0.2.23:8787\ncd ~/work\n")
        self.stage("host.md", f"http://{HOST}:8787\n")
        self.assertEqual(self.check("--staged", "--fix").returncode, 1)

    def test_denylist_blocks_and_replaces_names_no_pattern_knows(self):
        info = Path(self.git("rev-parse", "--git-dir").strip())
        if not info.is_absolute():
            info = self.repo / info
        (info / "info").mkdir(exist_ok=True)
        (info / "info" / "sensitive-words").write_text("# comment\n\\bbuildbox\\b ==> devbox\nsecret-team\n")
        self.stage("a.md", "vsterm forward buildbox 8787\n")
        self.assertEqual(self.check("--staged", "--fix").returncode, 0)
        self.assertEqual(self.git("show", ":a.md"), "vsterm forward devbox 8787\n")
        message = self.repo / "msg"
        message.write_text("Ask secret-team about buildbox\n# buildbox in a comment is ignored\n")
        result = self.check("--message", str(message), "--fix")
        self.assertEqual(result.returncode, 1)
        self.assertIn("message:1: denylisted name: secret-team", result.stderr)
        self.assertTrue(message.read_text().startswith("Ask secret-team about devbox\n"))

    def test_push_checks_new_commits_contents_messages_and_authors(self):
        self.stage("a.md", "clean\n")
        self.git("commit", "-q", "-m", "clean")
        base = self.git("rev-parse", "HEAD").strip()
        self.stage("b.md", f"{PRIVATE_IP}\n")
        self.git("-c", f"user.email={MAIL}", "commit", "-q", "-m", f"See {HOME_PATH}")
        head = self.git("rev-parse", "HEAD").strip()
        result = self.check("--push", stdin=f"refs/heads/main {head} refs/heads/main {base}\n")
        self.assertEqual(result.returncode, 1)
        for text in ("b.md:1: IP address", "message:1: personal path", "author: e-mail"):
            self.assertIn(text, result.stderr)
        self.assertNotIn("a.md", result.stderr)
        self.assertEqual(self.check("--push", stdin=f"refs/heads/main {base} refs/heads/main {base}\n").returncode, 0)
        unknown = "1" * 40  # a force-push over a commit this clone does not have
        result = self.check("--push", stdin=f"refs/heads/main {head} refs/heads/main {unknown}\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("b.md:1: IP address", result.stderr)


if __name__ == "__main__":
    unittest.main()
