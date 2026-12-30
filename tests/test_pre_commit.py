import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class CommitTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.git("init", "--quiet")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.org")
        hooks = Path(__file__).resolve().parents[1] / ".githooks"
        self.git("config", "core.hooksPath", str(hooks))
        (self.root / ".git/private-patterns").write_text("private-company\n")

    def git(self, *args, check=True):
        return subprocess.run(
            ["git", *args],
            cwd=self.root,
            capture_output=True,
            check=check,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )

    def hook(self):
        return self.git("hook", "run", "pre-commit", check=False)

    def test_scans_index_and_redacts_matches(self):
        path = self.root / "sample"
        path.write_text("PRIVATE%2DCompany")
        self.git("add", "sample")
        path.write_text("safe")
        result = self.hook()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"Private identifier", result.stderr)
        self.assertNotIn(b"PRIVATE%2DCompany", result.stderr)

    def test_blocks_forced_private_file(self):
        (self.root / ".env").write_text("")
        self.git("add", "-f", ".env")
        self.assertIn(b"Private file", self.hook().stderr)

    def test_missing_rules_block_commit(self):
        (self.root / ".git/private-patterns").unlink()
        self.assertIn(b"Configure private-patterns", self.hook().stderr)

    @unittest.skipUnless(shutil.which("gitleaks"), "Requires Gitleaks")
    def test_credential_and_clean_commit(self):
        path = self.root / "sample"
        token = "gh" + "p_" + "abcdefgh1234" * 3
        path.write_text("token = " + token)
        self.git("add", "sample")
        result = self.hook()
        self.assertIn(b"Gitleaks detected", result.stderr)
        self.assertNotIn(token.encode(), result.stderr)
        path.write_text("safe")
        self.git("add", "sample")
        path.write_text("private-company")
        self.assertEqual(self.hook().returncode, 0)
