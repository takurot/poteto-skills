"""Connect native Codex, the enrolled broker, and a disposable provider."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.test_takurot_autonomy_codex import MODEL, native_loopback

SHARED = Path(__file__).resolve().parents[1] / "skills-personal/src/shared"
sys.path.insert(0, str(SHARED))
try:
    from autonomy import BASE, Blocked, Broker, State, tools
    from autonomy_checkout import Checkout, CheckoutError, PushUncertain
    from autonomy_codex import codex_available, run_codex
    from autonomy_github import GITHUB_ACTIONS, GitHub, GitHubError, REPOSITORY, REPOSITORY_ID
    from autonomy_runner import Runner
finally:
    sys.path.pop(0)


def patch_text(path, before, after):
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1 +1 @@\n-{before}\n+{after}\n")


class ProviderFixture:
    def __init__(self, remote, git):
        self.remote = remote
        self.git = git
        self.repository_id = REPOSITORY_ID
        self.pr = None
        self.pr_attempts = 0
        self.pr_actor = 123
        self.pushes = []
        self.checks = []
        self.annotation_reads = []
        self.required = True
        self.check_conclusion = None
        self.issue_body = "Change sample.txt to a released value."
        self.wrong_context = False
        self.merge_commits = {}

    def tip(self, branch):
        try:
            return self.git(self.remote, "rev-parse", "--verify", f"refs/heads/{branch}")
        except subprocess.CalledProcessError:
            return None

    def request(self, method, path, params, body):
        if (method, path) == ("GET", "user"):
            return {"id": 123}
        prefix = f"repos/{REPOSITORY}"
        if path == prefix and method == "GET":
            return {"id": self.repository_id, "full_name": REPOSITORY,
                    "default_branch": BASE, "owner": {"type": "User"}, "has_pages": False,
                    "permissions": {"admin": True}}
        assert path.startswith(prefix + "/"), path
        path = path.removeprefix(prefix + "/")
        if method == "POST":
            assert path == "pulls" and self.pr is None and body["draft"] is False
            assert self.tip(body["head"]) and body["base"] == BASE
            self.pr_attempts += 1
            self.pr = {"number": 12, **body}
            raise GitHubError("fixture lost the successful create response")
        assert method == "GET", method
        if path.startswith("git/ref/heads/"):
            branch = path.removeprefix("git/ref/heads/")
            sha = self.tip(branch)
            return {"ref": f"refs/heads/{branch}", "object": {"type": "commit", "sha": sha}} if sha else None
        if path == "issues/46":
            return {"number": 46, "state": "open", "title": "Update the sample",
                    "body": self.issue_body}
        if path == "pulls":
            assert params["state"] == "all"
            return [{"number": 12}] if self.pr and params["head"] == f"takurot:{self.pr['head']}" else []
        if path == "pulls/12":
            branch = self.pr["head"]
            repo = {"id": REPOSITORY_ID}
            base, head = self.tip(BASE), self.tip(branch)
            if (base, head) not in self.merge_commits:
                tree = self.git(self.remote, "rev-parse", f"{head}^{{tree}}")
                self.merge_commits[base, head] = self.git(
                    self.remote, "commit-tree", tree, "-p", base, "-p", head, "-m", "fixture merge",
                )
            return {"number": 12, "state": "open", "draft": False, "merged": False,
                    "user": {"id": self.pr_actor},
                    "body": self.pr["body"],
                    "head": {"ref": branch, "sha": head, "repo": repo},
                    "base": {"ref": BASE, "sha": base, "repo": repo},
                    "merge_commit_sha": self.merge_commits[base, head]}
        if path == "rules/branches/main":
            return [{"type": "required_status_checks", "parameters": {"required_status_checks": [
                {"context": "Fixture", "integration_id": GITHUB_ACTIONS},
            ]}}] if self.required else []
        if path in {"branches/main/protection", "pages"}:
            return None
        if path == "hooks":
            return []
        if path == "actions/permissions":
            return {"enabled": True}
        if path == "actions/permissions/workflow":
            return {"default_workflow_permissions": "read", "can_approve_pull_request_reviews": False}
        if path in {"actions/secrets", "actions/runners", "environments"}:
            return {"total_count": 0}
        if self.pr:
            base, head = self.tip(BASE), self.tip(self.pr["head"])
            merge = self.merge_commits[base, head]
            if path == f"git/commits/{merge}":
                parents = self.git(self.remote, "show", "-s", "--format=%P", merge).split()
                if self.wrong_context:
                    parents[1] = "b" * 40
                return {"sha": merge, "parents": [{"sha": parent} for parent in parents]}
        if self.pr and path == f"commits/{merge}/check-runs":
            value = self.git(self.remote, "show", f"{head}:sample.txt")
            if not self.checks or self.checks[-1] != (head, value):
                self.checks.append((head, value))
            return {"total_count": 1, "check_runs": [{
                "id": 73, "name": "Fixture", "app": {"id": GITHUB_ACTIONS}, "head_sha": merge,
                "output": {"title": "Release value check"},
                "status": "in_progress" if self.check_conclusion == "pending" else "completed",
                "conclusion": self.check_conclusion or ("failure" if value == "first" else "success"),
            }]}
        if path == "check-runs/73/annotations":
            self.annotation_reads.append(self.tip(self.pr["head"]))
            return [{"path": "sample.txt", "start_line": 1, "end_line": 1,
                     "annotation_level": "failure", "message": "Expected released value."}]
        raise AssertionError((method, path, params))


@unittest.skipIf(os.environ.get("TAKUROT_OFFLINE_GATE") == "1",
                 "native host tests run outside the candidate's offline gate")
class EnrolledWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.runner = Runner()
        if not self.runner.available():
            self.skipTest("native macOS runner is unavailable")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.remote = self.root / "remote.git"
        self.user = self.root / "unchanged-user-checkout"
        self.git(self.root, "init", "--bare", str(self.remote))
        self.git(self.root, "init", "-b", BASE, str(self.user))
        self.write("docs/WORKFLOW.md", "approved workflow\n")
        self.write(".github/workflows/ci.yml", """name: Fixture
on: [push, pull_request]
permissions: {}
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - run: |
          git init
          git fetch --no-tags https://github.com/takurot/poteto-skills.git "$GITHUB_SHA"
          git checkout --detach FETCH_HEAD
      - run: python3 -m unittest
""")
        self.write(".gitignore", "ignored\n")
        self.write("sample.txt", "original\n")
        self.write("verify.py", "from pathlib import Path\n"
                  "assert Path('sample.txt').read_text().strip() in ('first', 'released')\n")
        self.anchor = self.advance("initial")
        self.workflow = self.git(self.user, "rev-parse", f"{self.anchor}:docs/WORKFLOW.md")
        self.state = State(self.root / "state")
        self.fixture = ProviderFixture(self.remote, self.git)

        class RecordingCheckout(Checkout):
            def push(checkout, branch, commit, expected_previous):
                super().push(branch, commit, expected_previous)
                self.fixture.pushes.append((branch, commit, expected_previous))
                if len(self.fixture.pushes) == 1:
                    raise PushUncertain("fixture lost the successful push response")

        self.checkout = lambda path: RecordingCheckout(path, remote=str(self.remote))
        self.broker = Broker(self.state, GitHub(REPOSITORY, transport=self.fixture.request),
                             self.runner, self.checkout, gates=(("python3", "-B", "verify.py"),),
                             poll_seconds=0, poll_attempts=1)
        self.broker.enroll(REPOSITORY_ID, self.anchor, self.workflow)

    def git(self, cwd, *args):
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.check_output(
            ["/usr/bin/git", "-c", "user.email=fixture@example.invalid", "-c",
             "user.name=Fixture", *args], cwd=cwd, env=env, stderr=subprocess.PIPE, text=True,
        ).strip()

    def write(self, name, contents):
        path = self.user / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)

    def advance(self, subject):
        self.git(self.user, "add", ".")
        self.git(self.user, "commit", "-m", subject)
        self.git(self.user, "push", str(self.remote), f"HEAD:refs/heads/{BASE}")
        return self.git(self.user, "rev-parse", "HEAD")

    def stage_and_commit(self, task, before="original", after="released"):
        dispatch = lambda name, arguments: self.broker.dispatch(task, name, arguments)
        dispatch("apply_patch", {"patch": patch_text("sample.txt", before, after)})
        return dispatch("commit", {"message": "fix: update sample"})["head"]

    @unittest.skipUnless(codex_available(), "supported native Codex required")
    def test_one_native_request_repairs_ci_and_reconciles_lost_responses(self):
        self.write("new-main.txt", "fast-forward main\n")
        new_base = self.advance("advance without a workflow change")
        self.write("sample.txt", "user tracked edit\n")
        self.write("untracked", "preserve untracked\n")
        self.write("ignored", "preserve ignored\n")
        status = self.git(self.user, "status", "--porcelain", "--ignored")
        task = self.broker.start(46, "pr")
        results = []

        def dispatch(name, arguments):
            result = self.broker.dispatch(task, name, arguments)
            results.append((name, result))
            return result

        steps = [
            ("context", {}), ("read_file", {"path": "docs/WORKFLOW.md"}),
            ("apply_patch", {"patch": patch_text("sample.txt", "original", "first")}),
            ("commit", {"message": "fix: update sample"}), ("verify", {}),
            ("publish", {}), ("ci_status", {}),
            ("apply_patch", {"patch": patch_text("sample.txt", "first", "released")}),
            ("commit", {"message": "fix: repair sample for CI"}), ("verify", {}),
            ("publish", {}), ("ci_status", {}), None,
        ]
        with native_loopback(steps) as (url, requests):
            run_codex("Fix Issue #46 through pull request and CI.", tools("pr"), dispatch,
                      model=MODEL, fixture_url=url, timeout=120)

        self.assertEqual(len(requests), len(steps))
        self.assertEqual([name for name, _ in results], [step[0] for step in steps[:-1]])
        self.assertEqual(results[0][1]["base"], new_base)
        self.assertEqual(results[1][1]["text"], "approved workflow\n")
        commits = [result["head"] for name, result in results if name == "commit"]
        self.assertEqual([result["status"] for name, result in results if name == "verify"],
                         ["pass", "pass"])
        self.assertEqual([result["status"] for name, result in results if name == "ci_status"],
                         ["fail", "pass"])
        self.assertEqual(self.fixture.pr_attempts, 1)
        branch = self.fixture.pr["head"]
        self.assertEqual(self.fixture.pushes, [(branch, commits[0], None),
                                               (branch, commits[1], commits[0])])
        self.assertEqual(self.fixture.checks, [(commits[0], "first"), (commits[1], "released")])
        self.assertEqual(self.fixture.tip(branch), commits[1])
        self.assertEqual(self.state.read(task)["status"], "workflow done")
        self.assertEqual(self.fixture.annotation_reads, [commits[0]])
        self.assertIn("Expected released value.", json.dumps(requests))
        self.assertEqual(self.git(self.user, "status", "--porcelain", "--ignored"), status)
        self.assertEqual([(self.user / path).read_text() for path in ("sample.txt", "untracked", "ignored")],
                         ["user tracked edit\n", "preserve untracked\n", "preserve ignored\n"])

    def test_policy_change_suspends_enrollment_even_after_revert(self):
        self.write("docs/WORKFLOW.md", "changed workflow\n")
        self.advance("change workflow")
        with self.assertRaises(Blocked):
            self.broker.start(46, "local")
        self.write("docs/WORKFLOW.md", "approved workflow\n")
        self.advance("restore workflow")
        with self.assertRaises(Blocked):
            self.broker.start(46, "local")
        self.assertEqual(self.state.read("enrollment")["status"], "suspended")
        self.assertEqual(self.fixture.pushes, [])

    def test_local_delivery_rejects_publication_and_fabricated_task(self):
        with self.assertRaises(Blocked):
            self.broker.dispatch("f" * 32, "context", {})
        task = self.broker.start(46, "local")
        with self.assertRaises(Blocked):
            self.broker.dispatch(task, "publish", {})
        head = self.stage_and_commit(task)
        self.assertEqual(self.broker.dispatch(task, "verify", {})["head"], head)
        self.assertEqual(self.fixture.pushes, [])
        self.assertEqual(self.fixture.pr_attempts, 0)
        self.broker.revoke()
        with self.assertRaises(Blocked):
            self.broker.dispatch(task, "context", {})

    def test_stale_ci_and_publication_safety_checks(self):
        task = self.broker.start(46, "pr")
        with self.assertRaises(CheckoutError):
            self.broker.dispatch(task, "apply_patch", {
                "patch": patch_text(".github/workflows/ci.yml", "name: Fixture", "name: Changed"),
            })
        head = self.stage_and_commit(task)
        with self.assertRaises(Blocked):
            self.broker.dispatch(task, "publish", {})
        self.assertEqual(self.fixture.pushes, [])
        self.assertEqual(self.broker.dispatch(task, "verify", {})["head"], head)
        self.fixture.required = False
        with self.assertRaises(GitHubError):
            self.broker.dispatch(task, "publish", {})
        self.assertEqual(self.fixture.pushes, [])
        self.fixture.required = True
        self.broker.dispatch(task, "publish", {})
        self.fixture.wrong_context = True
        self.assertEqual(self.broker.dispatch(task, "ci_status", {})["status"], "pending")
        self.assertEqual(self.fixture.checks, [])

    def test_resume_invalidates_same_sha_local_gate_evidence(self):
        task = self.broker.start(46, "pr")
        head = self.stage_and_commit(task)
        self.assertEqual(self.broker.dispatch(task, "verify", {})["status"], "pass")
        self.assertEqual(self.state.read(task)["verified"], head)
        resumed, earlier_status = self.broker.resume(task)
        self.assertEqual(earlier_status, "local evidence ready")
        self.assertEqual(resumed["head"], head)
        self.assertIsNone(resumed["verified"])
        with self.assertRaisesRegex(Blocked, "exact committed head"):
            self.broker.dispatch(task, "publish", {})
        self.assertEqual(self.fixture.pushes, [])

    def test_checkout_replacement_never_dispatches_publication(self):
        task = self.broker.start(46, "pr")
        self.stage_and_commit(task)
        self.broker.dispatch(task, "verify", {})
        original = self.state.root / task
        original.rename(self.state.root / "moved-checkout")
        self.checkout(original).initialize()
        with self.assertRaises(Blocked):
            self.broker.dispatch(task, "publish", {})
        self.assertEqual(self.fixture.pushes, [])
        self.assertEqual(self.fixture.pr_attempts, 0)

    def test_occupied_ref_is_rejected_even_at_the_proposed_head(self):
        task = self.broker.start(46, "pr")
        head = self.stage_and_commit(task)
        self.broker.dispatch(task, "verify", {})
        branch = self.state.read(task)["branch"]
        self.git(self.state.root / task, "push", str(self.remote), f"{head}:refs/heads/{branch}")
        with self.assertRaises(Blocked):
            self.broker.dispatch(task, "publish", {})
        self.assertEqual(self.fixture.tip(branch), head)
        self.assertEqual(self.fixture.pushes, [])
        self.assertEqual(self.fixture.pr_attempts, 0)

    def test_issue_scope_change_blocks_publication_after_local_pass(self):
        task = self.broker.start(46, "pr")
        head = self.stage_and_commit(task)
        self.assertEqual(self.broker.dispatch(task, "verify", {})["head"], head)
        self.fixture.issue_body = "This revised issue requests a different change."
        with self.assertRaisesRegex(Blocked, "Issue scope changed"):
            self.broker.dispatch(task, "publish", {})
        self.assertEqual(self.fixture.pushes, [])
        self.assertEqual(self.fixture.pr_attempts, 0)

    def test_policy_deletion_suspends_enrollment(self):
        (self.user / "docs/WORKFLOW.md").unlink()
        self.advance("remove workflow")
        with self.assertRaises(Blocked):
            self.broker.start(46, "local")
        self.assertEqual(self.state.read("enrollment")["status"], "suspended")

    def _publish_failing_change(self):
        task = self.broker.start(46, "pr")
        self.stage_and_commit(task, after="first")
        self.broker.dispatch(task, "verify", {})
        self.broker.dispatch(task, "publish", {})
        self.assertTrue(self.broker.dispatch(task, "ci_status", {})["repair_allowed"])
        return task

    def test_pass_on_same_head_blocks_further_edits(self):
        task = self._publish_failing_change()
        self.fixture.check_conclusion = "success"
        self.assertEqual(self.broker.dispatch(task, "ci_status", {})["status"], "pass")
        with self.assertRaises(Blocked):
            self.stage_and_commit(task, before="first")

    def test_pending_checks_block_repair_push_after_edit(self):
        task = self._publish_failing_change()
        self.stage_and_commit(task, before="first")
        self.broker.dispatch(task, "verify", {})
        self.fixture.check_conclusion = "pending"
        with self.assertRaises(Blocked):
            self.broker.dispatch(task, "publish", {})
        self.assertEqual(len(self.fixture.pushes), 1)
        self.assertEqual(self.broker.dispatch(task, "ci_status", {})["status"], "pending")
        self.fixture.check_conclusion = "failure"
        self.assertTrue(self.broker.dispatch(task, "ci_status", {})["repair_allowed"])
        self.assertEqual(self.state.read(task)["repairs"], 1)
        self.broker.dispatch(task, "publish", {})
        self.assertEqual(len(self.fixture.pushes), 2)

    def test_changed_base_requires_new_failure_observation_before_edit(self):
        task = self._publish_failing_change()
        self.write("independent.txt", "base advance\n")
        self.advance("advance base without changing policy")
        with self.assertRaises(Blocked):
            self.stage_and_commit(task, before="first")

    def test_pull_request_drift_blocks_the_ci_repair_push(self):
        task = self.broker.start(46, "pr")
        first = self.stage_and_commit(task, after="first")
        self.broker.dispatch(task, "verify", {})
        self.broker.dispatch(task, "publish", {})
        ci = self.broker.dispatch(task, "ci_status", {})
        self.assertTrue(ci["repair_allowed"])
        self.stage_and_commit(task, before="first")
        self.broker.dispatch(task, "verify", {})
        branch = self.fixture.pr["head"]
        self.fixture.pr_actor = 456
        with self.assertRaises(GitHubError):
            self.broker.dispatch(task, "publish", {})
        self.assertEqual(self.fixture.tip(branch), first)
        self.assertEqual(self.fixture.pushes, [(branch, first, None)])
        self.assertEqual(self.fixture.pr_attempts, 1)
