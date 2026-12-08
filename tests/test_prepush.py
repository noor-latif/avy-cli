import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "scripts" / "hooks" / "pre-push"
ZERO = "0" * 40


class PrePushTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.remote, self.repo, self.words = root / "remote.git", root / "work", root / "words.txt"
        self.words.write_text("# private\n\nSynthetic Street\nsecret-tenant-42\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        self.git("remote", "add", "origin", str(self.remote))
        self.commit("a.txt", "hello\n", "first")
        self.git("push", "-q", "origin", "main")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, name, text, message):
        (self.repo / name).write_text(text, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def run_hook(self, local, remote_sha, words=None):
        env = {**os.environ, "AVY_PRIVATE_WORDS": str(words or self.words)}
        line = f"refs/heads/main {local} refs/heads/main {remote_sha}\n"
        return subprocess.run([str(HOOK), "origin", str(self.remote)], input=line, text=True,
                              capture_output=True, cwd=self.repo, env=env)

    def test_clean_push_passes(self):
        base = self.git("rev-parse", "HEAD")
        head = self.commit("b.txt", "nothing private\n", "add b")
        self.assertEqual(self.run_hook(head, base).returncode, 0)

    def test_added_line_with_a_private_word_blocks_and_names_file_and_word(self):
        base = self.git("rev-parse", "HEAD")
        head = self.commit("b.txt", "lives on synthetic street 3\n", "add b")
        result = self.run_hook(head, base)
        self.assertEqual(result.returncode, 1)
        self.assertIn("b.txt: Synthetic Street", result.stderr)
        self.assertNotIn("secret-tenant-42", result.stderr)

    def test_commit_message_is_checked(self):
        base = self.git("rev-parse", "HEAD")
        head = self.commit("b.txt", "fine\n", "fix for SECRET-TENANT-42")
        result = self.run_hook(head, base)
        self.assertEqual(result.returncode, 1)
        self.assertIn("commit message", result.stderr)

    def test_removed_lines_do_not_block(self):
        self.commit("c.txt", "Synthetic Street\n", "private, already pushed")
        self.git("push", "-q", "--no-verify", "origin", "main")
        base = self.git("rev-parse", "HEAD")
        (self.repo / "c.txt").unlink()
        self.git("rm", "-q", "c.txt")
        self.git("commit", "-q", "-m", "remove it")
        self.assertEqual(self.run_hook(self.git("rev-parse", "HEAD"), base).returncode, 0)

    def test_new_branch_checks_only_commits_not_on_the_remote(self):
        self.git("checkout", "-q", "-b", "topic")
        head = self.commit("d.txt", "Synthetic Street\n", "topic work")
        self.assertEqual(self.run_hook(head, ZERO).returncode, 1)

    def test_deletion_and_missing_list_pass(self):
        self.assertEqual(self.run_hook(ZERO, self.git("rev-parse", "HEAD")).returncode, 0)
        head = self.commit("e.txt", "Synthetic Street\n", "x")
        result = self.run_hook(head, ZERO, words=Path(self.tmp.name) / "missing.txt")
        self.assertEqual(result.returncode, 0)
        self.assertIn("no private word list", result.stderr)


if __name__ == "__main__":
    unittest.main()
