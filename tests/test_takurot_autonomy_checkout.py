import importlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills-personal" / "src" / "shared"))
try:
    checkout_module = importlib.import_module("autonomy_checkout")
finally:
    sys.path.pop(0)

Checkout = checkout_module.Checkout
CheckoutError = checkout_module.CheckoutError
PushUncertain = checkout_module.PushUncertain


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.git_binary = (
            "/Library/Developer/CommandLineTools/usr/bin/git"
            if sys.platform == "darwin" and os.environ.get("TAKUROT_OFFLINE_GATE")
            else "/usr/bin/git"
        )
        self.remote = self.root / "remote.git"
        self.source = self.root / "user"
        self.git(self.root, "init", "--bare", str(self.remote))
        self.git(self.root, "init", "-b", "main", str(self.source))
        (self.source / "docs").mkdir()
        (self.source / "docs" / "WORKFLOW.md").write_text("verified policy\n")
        (self.source / "example.txt").write_text("original\n")
        self.git(self.source, "add", "docs/WORKFLOW.md", "example.txt")
        self.git(self.source, "commit", "-m", "initial")
        self.base = self.git(self.source, "rev-parse", "HEAD")
        self.git(self.source, "push", str(self.remote), "HEAD:refs/heads/main")
        self.branch = "issue/46-autonomy"
        self.checkout = Checkout(self.root / "task", git=self.git_binary, remote=str(self.remote))
        self.checkout.initialize()
        self.checkout.fetch_base(self.base)
        self.checkout.start(self.base, self.branch)

    def git(self, cwd, *args):
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.check_output(
            [self.git_binary, "-c", "user.email=fixture@example.invalid", "-c",
             "user.name=Fixture", *args],
            cwd=cwd, env=env, stderr=subprocess.PIPE, text=True,
        ).strip()

    def change(self, path, old, new):
        return (
            f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1 +1 @@\n-{old}\n+{new}\n"
        )

    def test_staged_snapshot_and_commit_preserve_user_checkout(self):
        (self.source / "example.txt").write_text("user edit\n")
        (self.source / "untracked").write_text("keep\n")
        policy = self.git(self.source, "rev-parse", "HEAD:docs/WORKFLOW.md")
        self.assertEqual(self.checkout.workflow_blob(self.base), policy)
        self.assertIn("example.txt", self.checkout.files())

        self.checkout.apply(self.change("example.txt", "original", "fixed"), publication=True)
        staged = self.checkout.candidate_tree()
        snapshot = self.checkout.snapshot(self.root / "snapshot")
        self.assertEqual((snapshot / "example.txt").read_text(), "fixed\n")
        self.assertFalse((snapshot / ".git").exists())
        self.assertEqual(self.checkout.read("example.txt", self.base), "original\n")
        revision = self.checkout.commit("fix: change example")
        self.assertEqual(self.checkout.head(), revision)
        self.assertEqual(self.checkout.tree(revision), staged)
        self.assertEqual(self.checkout.branch(), self.branch)
        self.assertEqual(self.checkout.candidate_tree(), staged)
        self.assertEqual(self.checkout.read("example.txt"), "fixed\n")
        self.assertTrue(self.checkout.is_ancestor(self.base, revision))
        self.assertEqual((self.source / "example.txt").read_text(), "user edit\n")
        self.assertEqual((self.source / "untracked").read_text(), "keep\n")

    def test_protected_file_and_git_metadata_leave_staging_unchanged(self):
        start = self.checkout.candidate_tree()
        with self.assertRaises(CheckoutError):
            self.checkout.apply(
                self.change("docs/WORKFLOW.md", "verified policy", "unapproved"),
                publication=True,
            )
        with self.assertRaises(CheckoutError):
            self.checkout.apply(
                "diff --git a/.git/config b/.git/config\nnew file mode 100644\n"
                "--- /dev/null\n+++ b/.git/config\n@@ -0,0 +1 @@\n+bad\n",
                publication=False,
            )
        self.assertEqual(self.checkout.candidate_tree(), start)

    def test_case_aliased_parent_directories_are_rejected(self):
        start = self.checkout.candidate_tree()
        patch_text = "".join(
            f"diff --git a/{path} b/{path}\nnew file mode 100644\n"
            f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+new\n"
            for path in ("docs/example.txt", "Docs/other.txt")
        )
        with self.assertRaises(CheckoutError):
            self.checkout.apply(patch_text, publication=False)
        self.assertEqual(self.checkout.candidate_tree(), start)

    def test_binds_to_actual_checkout_and_rejects_config_override(self):
        identity = self.checkout.identity()
        original = self.checkout.path / ".git" / "config"
        content = original.read_text()
        original.write_text(content + "[include]\npath = /tmp/unknown\n")
        with self.assertRaises(CheckoutError):
            self.checkout.head()
        original.write_text(content)
        moved = self.root / "old-task"
        self.checkout.path.rename(moved)
        self.checkout.initialize()
        self.assertNotEqual(self.checkout.identity(), identity)

    def test_git_environment_cannot_override_repo_or_helper(self):
        with patch.dict(os.environ, {
            "GIT_DIR": str(self.remote),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.hooksPath",
            "GIT_CONFIG_VALUE_0": str(self.source),
        }):
            self.assertEqual(self.checkout.head(), self.base)
            self.assertEqual(self.checkout.branch(), self.branch)

    def test_fetch_requires_exact_provider_observation(self):
        (self.source / "example.txt").write_text("advanced\n")
        self.git(self.source, "commit", "-am", "advanced")
        newer = self.git(self.source, "rev-parse", "HEAD")
        self.git(self.source, "push", str(self.remote), "HEAD:refs/heads/main")
        with self.assertRaises(CheckoutError):
            self.checkout.fetch_base(self.base)
        self.checkout.fetch_base(newer)
        self.assertTrue(self.checkout.is_ancestor(self.base, newer))
        self.assertFalse(self.checkout.is_ancestor(newer, self.base))

    def test_push_requires_absent_or_exact_owned_remote_ref(self):
        self.checkout.apply(self.change("example.txt", "original", "first"), publication=True)
        first = self.checkout.commit("fix: first edit")
        self.checkout.push(self.branch, first, None)
        self.checkout.apply(self.change("example.txt", "first", "second"), publication=True)
        second = self.checkout.commit("fix: second edit")
        with self.assertRaises(PushUncertain):
            self.checkout.push(self.branch, second, None)
        self.assertEqual(self.git(self.remote, "rev-parse", f"refs/heads/{self.branch}"), first)
        self.checkout.push(self.branch, second, first)
        self.assertEqual(self.git(self.remote, "rev-parse", f"refs/heads/{self.branch}"), second)
        with self.assertRaises(CheckoutError):
            self.checkout.push(self.branch, first, second)
        with self.assertRaises(CheckoutError):
            self.checkout.push("main", second, None)

    def test_concurrent_remote_branch_move_blocks_update(self):
        self.checkout.apply(self.change("example.txt", "original", "first"), publication=True)
        first = self.checkout.commit("fix: first edit")
        self.checkout.push(self.branch, first, None)
        self.git(self.source, "fetch", str(self.remote), f"refs/heads/{self.branch}")
        self.git(self.source, "checkout", "--detach", "FETCH_HEAD")
        (self.source / "example.txt").write_text("concurrent edit\n")
        self.git(self.source, "commit", "-am", "change the remote branch")
        concurrent = self.git(self.source, "rev-parse", "HEAD")
        self.git(self.source, "push", str(self.remote), f"HEAD:refs/heads/{self.branch}")
        self.checkout.apply(self.change("example.txt", "first", "second"), publication=True)
        second = self.checkout.commit("fix: second edit")
        self.assertTrue(self.checkout.is_ancestor(first, second))
        with self.assertRaises(PushUncertain):
            self.checkout.push(self.branch, second, first)
        self.assertEqual(self.git(self.remote, "rev-parse", f"refs/heads/{self.branch}"), concurrent)


if __name__ == "__main__":
    unittest.main()
