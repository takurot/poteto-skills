import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills-personal/src/shared"))

from autonomy_github import (
    GITHUB_ACTIONS, REPOSITORY, REPOSITORY_ID, GitHub, GitHubError, RepositoryIdentityError,
    UncertainPullRequest,
)

BASE = "1" * 40
HEAD = "2" * 40
MERGE = "3" * 40
BRANCH = "issue/46-takurot-" + "4" * 24
PREFIX = f"repos/{REPOSITORY}"
CONTEXT = "test-and-regenerate"


class GitHubFixture:
    def __init__(self):
        self.repository_id = REPOSITORY_ID
        self.opened = []
        self.posts = []
        self.lose_response = False
        self.hide_pull_requests = False
        self.required = [{"context": CONTEXT, "integration_id": GITHUB_ACTIONS}]
        self.base = BASE
        self.head = HEAD
        self.parents = [BASE, HEAD]
        self.merge = MERGE
        self.runs = [{
            "id": 73, "name": CONTEXT, "head_sha": MERGE, "app": {"id": GITHUB_ACTIONS},
            "status": "completed", "conclusion": "success",
        }]
        self.annotations = []
        self.annotation_reads = []
        self.hooks = []
        self.permissions = {"default_workflow_permissions": "read", "can_approve_pull_request_reviews": False}
        self.legacy = None
        self.counts = {"actions/secrets": 0, "actions/runners": 0, "environments": 0}

    def __call__(self, method, path, params, body):
        if path == "user" and method == "GET":
            return {"id": 2}
        if path != PREFIX and not path.startswith(PREFIX + "/"):
            raise AssertionError(f"unexpected endpoint {path}")
        suffix = path[len(PREFIX):].lstrip("/")
        if suffix == "pulls" and method == "POST":
            self.posts.append(body)
            number = 69
            self.opened.append({
                "number": number, "state": "open", "draft": body["draft"], "merged": False,
                "body": body["body"], "merge_commit_sha": MERGE, "user": {"id": 2},
                "head": {"ref": body["head"], "sha": self.head, "repo": {"id": self.repository_id}},
                "base": {"ref": body["base"], "sha": self.base, "repo": {"id": self.repository_id}},
            })
            if self.lose_response:
                raise GitHubError("synthetic lost response")
            return {"number": number}
        if method != "GET":
            raise AssertionError(f"unexpected method {method}")
        if suffix == "pulls":
            assert params["head"] == f"takurot:{BRANCH}"
            assert params["state"] == "all"
            return [] if self.hide_pull_requests else self.opened
        if suffix == "pulls/69":
            return self.opened[0]
        if suffix == f"git/commits/{self.merge}":
            return {"sha": self.merge, "parents": [{"sha": parent} for parent in self.parents]}
        if suffix == f"commits/{self.merge}/check-runs":
            return {"total_count": len(self.runs), "check_runs": self.runs}
        if suffix == "check-runs/73/annotations":
            self.annotation_reads.append(params)
            return self.annotations
        if suffix == "hooks":
            return self.hooks
        if suffix in self.counts:
            return {"total_count": self.counts[suffix]}
        return {
            "": {"id": self.repository_id, "full_name": REPOSITORY, "default_branch": "main",
                 "owner": {"type": "User"}, "permissions": {"admin": True}, "has_pages": False},
            "issues/46": {"number": 46, "state": "open", "title": "A task", "body": "Task details"},
            "git/ref/heads/main": {"ref": "refs/heads/main", "object": {"type": "commit", "sha": self.base}},
            f"git/ref/heads/{BRANCH}": {
                "ref": f"refs/heads/{BRANCH}", "object": {"type": "commit", "sha": self.head},
            },
            "rules/branches/main": [
                {"type": "required_status_checks", "parameters": {"required_status_checks": self.required}}
            ],
            "branches/main/protection": self.legacy,
            "actions/permissions": {"enabled": True},
            "actions/permissions/workflow": self.permissions,
        }[suffix]


class GitHubDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.fixture = GitHubFixture()
        self.github = GitHub(REPOSITORY, transport=self.fixture)
        self.target = {"branch": BRANCH, "base": "main", "head": HEAD, "issue": 46}

    def test_identity_and_scoped_issue_read(self):
        self.assertEqual(self.github.repository_id(), REPOSITORY_ID)
        self.assertEqual(self.github.base_tip("main"), BASE)
        self.assertEqual(
            self.github.issue(46),
            {"number": 46, "state": "open", "title": "A task", "body": "Task details"},
        )
        self.fixture.repository_id = REPOSITORY_ID + 1
        with self.assertRaises(RepositoryIdentityError):
            self.github.ensure_pull_request(**self.target)
        self.assertEqual(self.fixture.posts, [])

    def test_lost_create_response_reconciles_exactly_one_pull_request(self):
        self.fixture.lose_response = True
        opened = self.github.ensure_pull_request(**self.target)
        self.assertEqual(opened.number, 69)
        self.assertEqual(self.github.ensure_pull_request(**self.target, allow_create=False), opened)
        self.assertEqual(len(self.fixture.posts), 1)

    def test_prior_unobservable_create_may_reconcile_without_second_mutation(self):
        self.fixture.hide_pull_requests = True
        with self.assertRaises(UncertainPullRequest):
            self.github.ensure_pull_request(**self.target)
        with self.assertRaises(UncertainPullRequest):
            self.github.ensure_pull_request(**self.target, allow_create=False)
        self.fixture.hide_pull_requests = False
        self.assertEqual(self.github.ensure_pull_request(**self.target, allow_create=False).number, 69)
        self.assertEqual(len(self.fixture.posts), 1)

    def test_wrong_or_occupied_destination_does_not_create(self):
        with self.assertRaises(GitHubError):
            self.github.ensure_pull_request(**{**self.target, "base": "foreign"})
        self.fixture.head = "a" * 40
        with self.assertRaises(GitHubError):
            self.github.ensure_pull_request(**self.target)
        self.assertEqual(self.fixture.posts, [])
        self.fixture.head = HEAD
        self.github.ensure_pull_request(**self.target)
        self.fixture.opened[0]["user"]["id"] = 6
        with self.assertRaises(GitHubError):
            self.github.ensure_pull_request(**self.target)
        self.fixture.opened[0]["user"]["id"] = 2
        self.fixture.opened[0]["base"]["repo"]["id"] = REPOSITORY_ID + 1
        with self.assertRaises(GitHubError):
            self.github.ensure_pull_request(**self.target)
        self.assertEqual(len(self.fixture.posts), 1)

    def test_provider_requires_pinned_checks_and_safe_actions_configuration(self):
        self.assertEqual(
            [(check.context, check.app_id) for check in self.github.publication_policy("main").required],
            [(CONTEXT, GITHUB_ACTIONS)],
        )
        self.fixture.required[0]["integration_id"] = -1
        with self.assertRaises(GitHubError):
            self.github.publication_policy("main")
        self.fixture.required[0]["integration_id"] = GITHUB_ACTIONS
        self.fixture.counts["environments"] = 1
        with self.assertRaises(GitHubError):
            self.github.publication_policy("main")
        self.fixture.counts["environments"] = 0
        self.fixture.permissions["default_workflow_permissions"] = "write"
        with self.assertRaises(GitHubError):
            self.github.publication_policy("main")
        self.fixture.permissions["default_workflow_permissions"] = "read"
        self.fixture.required = []
        with self.assertRaises(GitHubError):
            self.github.publication_policy("main")

    def test_required_ci_uses_exact_head_base_and_app(self):
        policy = self.github.publication_policy("main")
        pr = self.github.ensure_pull_request(**self.target)
        self.assertEqual(self.github.checks(pr=pr, base_tip=BASE, policy=policy), "pass")
        run = self.fixture.runs[0]
        run["conclusion"] = "failure"
        self.assertEqual(self.github.checks(pr=pr, base_tip=BASE, policy=policy), "fail")
        run["conclusion"] = "skipped"
        self.assertEqual(self.github.checks(pr=pr, base_tip=BASE, policy=policy), "blocked")
        run["status"] = "in_progress"
        self.assertEqual(self.github.checks(pr=pr, base_tip=BASE, policy=policy), "pending")
        run["status"], run["conclusion"] = "completed", "success"
        run["app"]["id"] = 77
        self.assertEqual(self.github.checks(pr=pr, base_tip=BASE, policy=policy), "pending")
        run["app"]["id"], run["head_sha"] = GITHUB_ACTIONS, HEAD
        self.assertEqual(self.github.checks(pr=pr, base_tip=BASE, policy=policy), "blocked")
        run["head_sha"] = MERGE
        self.fixture.parents[1] = "b" * 40
        self.assertEqual(self.github.checks(pr=pr, base_tip=BASE, policy=policy), "pending")
        self.fixture.parents[1] = HEAD
        self.fixture.required.append({"context": "New requirement", "integration_id": GITHUB_ACTIONS})
        self.assertEqual(self.github.checks(pr=pr, base_tip=BASE, policy=policy), "pending")
        self.fixture.base = "c" * 40
        self.assertEqual(self.github.checks(pr=pr, base_tip=BASE, policy=policy), "pending")

    def test_required_ci_rejects_replaced_merge_commit_with_same_parents(self):
        policy = self.github.publication_policy("main")
        pr = self.github.ensure_pull_request(**self.target)
        self.fixture.merge = "d" * 40
        self.fixture.opened[0]["merge_commit_sha"] = self.fixture.merge
        self.fixture.runs[0].update(head_sha=self.fixture.merge, conclusion="failure")
        self.assertEqual(self.github.checks(pr=pr, base_tip=BASE, policy=policy), "pending")

    def test_active_or_unverifiable_repository_webhooks_block_publication(self):
        self.fixture.hooks = [{"active": False}]
        self.github.publication_policy("main")
        for hooks in ([{"active": True}], [{}], None, [{"active": False}] * 100):
            with self.subTest(hooks=hooks), self.assertRaises(GitHubError):
                self.fixture.hooks = hooks
                self.github.publication_policy("main")

    def test_failure_diagnostics_bound_to_required_app_and_exact_merge(self):
        policy = self.github.publication_policy("main")
        pr = self.github.ensure_pull_request(**self.target)
        self.assertEqual(self.github.failure_details(pr=pr, base_tip=BASE, policy=policy), [])
        self.fixture.runs[0].update({"conclusion": "failure", "output": {"title": "Regression\x00"}})
        annotation = {"path": "test.py", "start_line": 4, "end_line": 6,
                      "annotation_level": "failure",
                      "message": "Expected value was 3 ghp_" + "X" * 32}
        self.fixture.annotations = [annotation, {**annotation, "annotation_level": "notice"}]
        self.assertEqual(self.github.failure_details(pr=pr, base_tip=BASE, policy=policy), [{
            "name": CONTEXT, "title": "Regression", "annotations": [{
                "path": "test.py", "start_line": 4, "end_line": 6,
                "message": "Expected value was 3 [redacted]",
            }],
        }])
        self.assertEqual(len(self.fixture.annotation_reads), 1)
        self.fixture.parents[1] = "b" * 40
        self.assertEqual(self.github.failure_details(pr=pr, base_tip=BASE, policy=policy), [])
        self.fixture.parents[1] = HEAD
        self.fixture.runs[0]["app"]["id"] = 77
        self.assertEqual(self.github.failure_details(pr=pr, base_tip=BASE, policy=policy), [])
        self.assertEqual(len(self.fixture.annotation_reads), 1)


if __name__ == "__main__":
    unittest.main()
