import concurrent.futures
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from scripts import build_noodle


SOURCE = Path(__file__).resolve().parents[1] / "skills-personal/src/noodle"
SCRIPT = SOURCE / "scripts/noodle_project.py"


class NoodleProjectTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.repo = Path(home.name).resolve() / "repo"
        self.repo.mkdir()
        for args in (
            ("init", "-qb", "main"),
            ("config", "user.name", "Fixture"),
            ("config", "user.email", "fixture@example.invalid"),
            ("commit", "--allow-empty", "-qm", "Fixture"),
        ):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--project", str(self.repo), *args],
            cwd=self.repo, capture_output=True, text=True,
        )

    def test_project_helper_and_distribution_accept_the_same_artifact(self):
        helper = runpy.run_path(str(SCRIPT))
        self.assertEqual(helper["NOODLE_SHA256"], build_noodle.NOODLE_SHA256)

    def test_raw_human_approval_refuses_delegated_mode(self):
        self.assertEqual(self.cli("init").returncode, 0)
        (self.repo / ".noodle/delegated-mode").write_text("{}")
        result = self.cli("approve", "fixture", "a" * 40, "--retry")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("delegated mode", result.stderr)
        self.assertFalse((self.repo / ".noodle/control.ndjson").exists())

    def test_initialization_is_repeatable_and_keeps_existing_ignore(self):
        ignore = self.repo / ".gitignore"
        ignore.write_text("notes.txt\n")
        for _ in range(2):
            result = self.cli("init")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(ignore.read_text(), "notes.txt\n.noodle/\n.worktrees\n")
        self.assertTrue((self.repo / ".noodle/skills/execute/SKILL.md").is_file())

    def test_conflict_precedes_project_writes(self):
        config = self.repo / ".noodle.toml"
        config.write_text('mode = "auto"\n')
        result = self.cli("init")
        self.assertEqual(result.returncode, 1)
        self.assertIn("conflict", result.stderr)
        self.assertEqual(config.read_text(), 'mode = "auto"\n')
        self.assertFalse((self.repo / ".noodle").exists())

    def test_initialize_can_fill_previously_unset_codex_directory(self):
        self.assertEqual(self.cli("init").returncode, 0)
        directory = self.repo.parent / "codex-bin"
        directory.mkdir()
        self.assertEqual(self.cli("init", "--codex-dir", str(directory)).returncode, 0)
        self.assertIn(str(directory), (self.repo / ".noodle.toml").read_text())
        self.assertEqual(self.cli("init").returncode, 0)

    def test_task_retry_is_serialized_and_conflicts_preserve_original(self):
        self.assertEqual(self.cli("init").returncode, 0)
        def submit(_):
            return self.cli("add", "task-1", "Write a fixture")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(submit, range(8)))
        self.assertTrue(all(result.returncode == 0 for result in results))
        backlog = self.repo / ".noodle/backlog.json"
        rows = json.loads(backlog.read_text())
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.cli("add", "task-1", "Different fixture").returncode, 1)
        self.assertEqual(json.loads(backlog.read_text()), rows)

    def test_symlink_state_is_refused(self):
        outside = self.repo.parent / "outside"
        outside.mkdir()
        (self.repo / ".noodle").symlink_to(outside, target_is_directory=True)
        self.assertEqual(self.cli("init").returncode, 1)
        self.assertEqual(list(outside.iterdir()), [])

    def test_unapproved_binary_is_never_started(self):
        binary = self.repo.parent / "noodle"
        marker = self.repo / "executed"
        binary.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        binary.chmod(0o700)
        self.assertEqual(self.cli("init").returncode, 0)
        result = self.cli("start", "--noodle", str(binary))
        self.assertEqual(result.returncode, 1)
        self.assertFalse(marker.exists())

    def test_doctor_refuses_project_git_hooks_before_launch(self):
        self.assertEqual(self.cli("init").returncode, 0)
        hooks = self.repo / ".git/hooks"
        hook = hooks / "reference-transaction"
        hook.write_text("#!/bin/sh\nexit 0\n")
        hook.chmod(0o700)
        result = self.cli("doctor", "--noodle", str(self.repo.parent / "noodle"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("Git hooks", result.stderr)

    def test_status_works_without_binary_or_initialization(self):
        response = self.cli("status")
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertFalse(json.loads(response.stdout)["initialized"])

    def test_backlog_adapter_sync_uses_one_object_per_line(self):
        self.assertEqual(self.cli("init").returncode, 0)
        self.assertEqual(self.cli("add", "task-1", "One").returncode, 0)
        self.assertEqual(self.cli("add", "task-2", "Two").returncode, 0)
        output = subprocess.check_output(
            [sys.executable, "-IB", str(SOURCE / "templates/backlog.py"), "sync"],
            cwd=self.repo, text=True,
        )
        self.assertEqual([json.loads(line)["id"] for line in output.splitlines()], ["task-1", "task-2"])

    def test_review_approval_requires_exact_tip_and_is_repeatable(self):
        self.assertEqual(self.cli("init").returncode, 0)
        tip = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.repo, text=True,
        ).strip()
        subprocess.run(["git", "branch", "fixture-0-execute"], cwd=self.repo, check=True)
        state = self.repo / ".noodle"
        (state / "pending-review.json").write_text(json.dumps({"items": [{
            "order_id": "fixture", "worktree_name": "fixture-0-execute",
        }]}))
        self.assertEqual(self.cli("approve", "fixture", "0" * 40).returncode, 1)
        queue = state / "control.ndjson"
        self.assertFalse(queue.exists())
        for _ in range(2):
            result = self.cli("approve", "fixture", tip)
            self.assertEqual(result.returncode, 0, result.stderr)
        lines = queue.read_text().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["action"], "merge")
        self.assertEqual(json.loads(lines[0])["expected_commit"], tip)
        self.assertEqual(json.loads(lines[0])["expected_target"], "main")
        first = json.loads(lines[0])
        queue.write_text("")
        (state / "control-ack.ndjson").write_text(
            json.dumps({"id": first["id"], "status": "error"}) + "\n"
        )
        self.assertEqual(self.cli("approve", "fixture", tip).returncode, 1)
        for _ in range(2):
            self.assertEqual(self.cli("approve", "fixture", tip, "--retry").returncode, 0)
        remaining = queue.read_text().splitlines()
        self.assertEqual(len(remaining), 1)
        self.assertNotEqual(json.loads(remaining[0])["id"], first["id"])

    def test_doctor_rejects_branch_merge_options(self):
        self.assertEqual(self.cli("init").returncode, 0)
        subprocess.run(["git", "config", "branch.main.mergeOptions", "--squash"],
                       cwd=self.repo, check=True)
        result = self.cli("doctor", "--noodle", str(self.repo.parent / "noodle"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("unsupported external integration", result.stderr)

    def test_initialization_keeps_private_state_effectively_ignored(self):
        (self.repo / ".gitignore").write_text(".noodle/\n!.noodle/\n.worktrees\n")
        self.assertEqual(self.cli("init").returncode, 0)
        self.assertEqual(subprocess.run(["git", "check-ignore", "--quiet", ".noodle/backlog.json"],
                                        cwd=self.repo).returncode, 0)

    def test_unrelated_ignore_pattern_does_not_cover_runtime_directories(self):
        (self.repo / ".gitignore").write_text("check\n")
        self.assertEqual(self.cli("init").returncode, 0)
        for path in (".noodle/backlog.json", ".worktrees/worker/README"):
            self.assertEqual(subprocess.run(["git", "check-ignore", "--quiet", path],
                                            cwd=self.repo).returncode, 0)

    def test_conflicting_backlog_lock_is_detected_before_initialization(self):
        state = self.repo / ".noodle"
        state.mkdir()
        (state / "backlog.lock").mkdir()
        result = self.cli("init")
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.repo / ".noodle.toml").exists())
        self.assertFalse((self.repo / ".gitignore").exists())

    def test_existing_backlog_with_invalid_task_id_is_refused(self):
        state = self.repo / ".noodle"
        state.mkdir()
        (state / "backlog.json").write_text(
            '[{"id":"Invalid_id","title":"Fixture","status":"open"}]\n'
        )
        self.assertEqual(self.cli("init").returncode, 1)
        self.assertFalse((self.repo / ".noodle.toml").exists())

    def test_foreground_runner_forwards_sigterm_to_its_child(self):
        image = b"""#!/bin/sh
set -eu
test -x "$NOODLE_CODEX_EXEC_DIR/codex"
trap 'touch stopped; exit 0' TERM
touch started
while :; do sleep 0.1; done
"""
        code = (
            "from pathlib import Path; import runpy; "
            f"start = runpy.run_path({str(SCRIPT)!r})['start']; "
            f"raise SystemExit(start(Path.cwd(), {image!r}, "
            "{'codex': b'fixture'}, Path.cwd()))"
        )
        child = subprocess.Popen([sys.executable, "-B", "-c", code], cwd=self.repo)
        try:
            deadline = time.monotonic() + 5
            while not (self.repo / "started").exists():
                self.assertIsNone(child.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.05)
            child.send_signal(signal.SIGTERM)
            self.assertEqual(child.wait(timeout=5), 0)
            self.assertTrue((self.repo / "stopped").exists())
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=5)
