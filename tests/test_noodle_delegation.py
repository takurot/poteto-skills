"""Acceptance tests for the local Noodle approval broker."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills-personal/src/noodle/scripts"
sys.path.insert(0, str(SCRIPTS))
import noodle_delegation as broker
from noodle_project import config_for, git


WORKER_THREAD = "11111111-1111-4111-8111-111111111111"
REVIEW_THREAD = "22222222-2222-4222-8222-222222222222"


class DelegationTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        root = Path(directory).resolve()
        self.project = root / "repo"
        self.project.mkdir()
        self.runtime = self.project / ".noodle"
        self.runtime.mkdir()
        (self.runtime / "backlog.json").write_text(json.dumps([
            {"id": "item-1", "title": "Implement the fixture.", "status": "open"},
        ]))
        (self.project / ".noodle.toml").write_text(config_for("", "fixture"))
        self.authority = root / "authority"
        self.authority.mkdir(mode=0o700)
        git(self.project, "init", "-q", "-b", "main")
        git(self.project, "config", "user.name", "Fixture")
        git(self.project, "config", "user.email", "fixture@example.invalid")
        git(self.project, "commit", "-qm", "base", "--allow-empty")
        self.base = git(self.project, "rev-parse", "HEAD")
        git(self.project, "switch", "-qc", "worker")
        git(self.project, "commit", "-qm", "candidate", "--allow-empty")
        self.commit = git(self.project, "rev-parse", "HEAD")
        git(self.project, "switch", "-q", "main")
        binary = str(Path(sys.executable).resolve(strict=True))
        self.policy = {"test": [binary], "ocr": binary,
                       "model": "fixture", "timeout": 15}
        self.pending = {"items": [{"order_id": "item-1", "worktree_name": "worker",
                                   "session_id": "implementation-session"}]}

    def register(self, **changes):
        self.lease = broker.register(
            self.project, self.runtime, self.authority, 90, "item-1",
            "refs/heads/main", int(time.time()) + 120, self.policy,
            **changes,
        )
        (self.runtime / "pending-review.json").write_text(json.dumps(self.pending))
        session = self.runtime / "sessions" / "implementation-session"
        session.mkdir(parents=True)
        (session / "raw.ndjson").write_text(json.dumps({"type": "thread.started", "thread_id": WORKER_THREAD}) + "\n")

    def review(self, verdict="approved", checks=("a" * 64, "b" * 64), side_effect=None, reviewer=REVIEW_THREAD):
        def run(*_):
            if side_effect:
                side_effect()
            return (*checks, (verdict, reviewer))

        with patch.object(broker, "evaluate", side_effect=run):
            return broker.review_once(self.project, self.runtime, self.authority, None, None)

    def test_approval_binds_all_refs_and_never_updates_git_directly(self):
        self.register()
        self.assertEqual(self.review(), "approved")
        command = json.loads((self.authority / "apply.json").read_text())
        self.assertEqual(command["commit"], self.commit)
        self.assertEqual(command["base"], self.base)
        self.assertEqual(command["worker_session_id"], "implementation-session")
        self.assertNotEqual(command["reviewer_session_id"], "implementation-session")
        self.assertEqual(command["delegation_id"], self.lease["id"])
        self.assertEqual(command["policy_digest"], self.lease["policy_digest"])
        self.assertEqual(git(self.project, "rev-parse", "HEAD"), self.base)
        with patch.object(broker, "evaluate", side_effect=AssertionError("review relaunched")):
            self.assertEqual(broker.review_once(self.project, self.runtime, self.authority, None, None),
                             "approved")
        self.assertEqual(json.loads((self.authority / "apply.json").read_text()), command)

    def test_reviewer_cannot_claim_the_implementation_thread(self):
        self.register()
        self.assertEqual(self.review(reviewer=WORKER_THREAD), "undecided")
        self.assertFalse((self.authority / "apply.json").exists())

    def test_existing_human_review_cannot_be_enrolled(self):
        (self.runtime / "pending-review.json").write_text(json.dumps(self.pending))
        with self.assertRaisesRegex(ValueError, "pending human review"):
            self.register()

    def test_stale_authority_does_not_revoke_a_new_delegation(self):
        self.register()
        active = self.authority.with_name("active-authority")
        active.mkdir(mode=0o700)
        broker.save(active / "lease.json", {**self.lease, "id": "b" * 64})
        broker.save(self.runtime / "delegated-mode", {"id": "b" * 64, "authority": str(active),
                                                       "adapter_digest": "c" * 64})
        with self.assertRaisesRegex(ValueError, "active delegation"):
            broker.revoke(self.authority, self.project)
        self.assertFalse(broker.read(self.authority / "lease.json")["revoked"])

    def test_emergency_revocation_works_without_the_checkout(self):
        self.register()
        self.project.rename(self.project.with_name("moved-checkout"))
        broker.revoke(self.authority, self.project)
        self.assertTrue(broker.read(self.authority / "lease.json")["revoked"])

    def test_emergency_revocation_survives_a_truncated_marker(self):
        self.register()
        for malformed in ("{", "{}", "[]", '{"id": 1}'):
            with self.subTest(malformed=malformed):
                broker.save(self.authority / "lease.json", self.lease)
                (self.runtime / "delegated-mode").write_text(malformed)
                broker.revoke(self.authority, self.project)
                self.assertTrue(broker.read(self.authority / "lease.json")["revoked"])

    def test_emergency_revocation_ignores_unusable_marker_bytes(self):
        self.register()
        marker_path = self.runtime / "delegated-mode"
        marker = marker_path.read_bytes()
        active = self.authority.with_name("active-authority")
        active.mkdir(mode=0o700)
        broker.save(active / "lease.json", {**self.lease, "id": "b" * 64})
        other = json.dumps({"id": "b" * 64, "authority": str(active), "adapter_digest": "c" * 64}).encode()
        for unusable in (other + b" " * (16 << 10), other.decode().encode("utf-16"),
                         marker.replace(str(self.authority).encode(), (str(self.authority) + "/.").encode())):
            with self.subTest(size=len(unusable)):
                broker.save(self.authority / "lease.json", self.lease)
                marker_path.write_bytes(unusable)
                broker.revoke(self.authority, self.project)
                self.assertTrue(broker.read(self.authority / "lease.json")["revoked"])

    def test_revocation_during_review_cannot_be_published(self):
        self.register()
        self.assertEqual(self.review(side_effect=lambda: broker.revoke(self.authority)), "revoked")
        self.assertFalse((self.authority / "apply.json").exists())

    def test_moved_target_during_review_cannot_be_published(self):
        self.register()
        self.assertEqual(self.review(side_effect=lambda: git(
            self.project, "update-ref", "refs/heads/main", self.commit, self.base)), "conflict")
        self.assertFalse((self.authority / "apply.json").exists())

    def test_scope_rejects_other_task_without_running_review(self):
        self.register()
        self.pending["items"][0]["order_id"] = "other"
        (self.runtime / "pending-review.json").write_text(json.dumps(self.pending))
        with patch.object(broker, "evaluate", side_effect=AssertionError("review launched")):
            self.assertEqual(broker.review_once(self.project, self.runtime, self.authority, None, None),
                             "review_pending")

    def test_evidence_or_reviewer_failure_cannot_be_published(self):
        self.register()
        self.assertEqual(self.review(checks=("a" * 64, None)), "undecided")
        self.assertFalse((self.authority / "apply.json").exists())

    def test_expired_lease_cannot_start_a_reviewer(self):
        self.register()
        with patch.object(broker.time, "time", return_value=self.lease["expires_at"]), \
                patch.object(broker, "evaluate", side_effect=AssertionError("review launched")):
            self.assertEqual(broker.review_once(self.project, self.runtime, self.authority, None, None), "expired")

    def test_checkout_git_directory_replacement_invalidates_lease(self):
        self.register()
        (self.project / ".git").rename(self.project / "old-git")
        git(self.project, "init", "-q", "-b", "main")
        with self.assertRaisesRegex(ValueError, "different checkout"):
            broker.review_once(self.project, self.runtime, self.authority, None, None)

    def test_moved_target_conflict_cannot_be_retried_after_ref_is_restored(self):
        self.register()
        with patch.object(broker, "evaluate", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            broker.review_once(self.project, self.runtime, self.authority, None, None)
        git(self.project, "update-ref", "refs/heads/main", self.commit, self.base)
        self.assertEqual(self.review(), "conflict")
        git(self.project, "update-ref", "refs/heads/main", self.base, self.commit)
        with patch.object(broker, "evaluate", side_effect=AssertionError("review relaunched")):
            self.assertEqual(broker.review_once(self.project, self.runtime, self.authority, None, None), "conflict")

    def test_present_ocr_evidence_covers_the_exact_range(self):
        source = {"resolved_base": self.base, "resolved_head": self.commit,
                  "mode": "range", "exact_range": f"{self.base}..{self.commit}"}
        coverage = {"selected": [{"item_id": "one"}], "completed": [{"item_id": "one"}],
                    "reused": [], "failed": [], "excluded": [], "waived": []}
        report = {"manifest": {"terminal_state": "complete", "input": source, "coverage": coverage},
                  "status": "complete", "comments": []}
        self.assertTrue(broker.complete_ocr(report, self.base, self.commit))
        self.assertFalse(broker.complete_ocr(report, self.base, self.base))
        coverage["failed"] = [{"item_id": "two"}]
        self.assertFalse(broker.complete_ocr(report, self.base, self.commit))
        coverage["failed"] = None
        self.assertFalse(broker.complete_ocr(report, self.base, self.commit))
        coverage["failed"] = []
        coverage["selected"] = coverage["completed"] = [{"item_id": None}]
        self.assertFalse(broker.complete_ocr(report, self.base, self.commit))

    def test_register_rejects_unknown_ref_and_authority_in_checkout(self):
        for authority, target in ((self.authority, "refs/heads/worker"),
                                  (self.runtime, "refs/heads/main")):
            with self.subTest(authority=authority, target=target), self.assertRaises(ValueError):
                broker.register(self.project, self.runtime, authority, 90, "item-1", target,
                                int(time.time()) + 120, self.policy)


if __name__ == "__main__":
    unittest.main()
