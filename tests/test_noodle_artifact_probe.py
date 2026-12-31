import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


PROBE = Path(__file__).resolve().parents[1] / "docs/evidence/issue-85-artifact.py"


class NoodleArtifactProbeTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.candidate = self.root / "noodle"
        self.candidate.write_text('#!/bin/sh\nprintf v0.1.5\ntouch "$0.invoked"\n')
        self.candidate.chmod(0o700)
        self.digest = hashlib.sha256(self.candidate.read_bytes()).hexdigest()

    def probe(self, candidate=None, digest=None):
        return subprocess.run(
            [sys.executable, str(PROBE), str(candidate or self.candidate),
             digest if digest is not None else self.digest],
            capture_output=True, text=True, check=False,
        )

    def test_matching_artifact_is_not_executed(self):
        result = self.probe()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "artifact digest matched")
        self.assertFalse(self.candidate.with_suffix(".invoked").exists())

    def test_same_version_with_different_bytes_is_refused(self):
        self.candidate.write_text(self.candidate.read_text() + "# different build\n")
        result = self.probe()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("digest mismatch", result.stderr)
        self.assertFalse(self.candidate.with_suffix(".invoked").exists())

    def test_missing_or_non_executable_candidate_is_refused(self):
        self.candidate.chmod(0o600)
        self.assertEqual(self.probe().returncode, 1)
        self.assertEqual(self.probe(self.root / "missing").returncode, 1)

    def test_symlink_and_non_regular_file_are_refused(self):
        alias = self.root / "alias"
        alias.symlink_to(self.candidate)
        self.assertEqual(self.probe(alias).returncode, 1)
        self.assertEqual(self.probe(self.root).returncode, 1)

    def test_digest_must_be_explicit_sha256(self):
        result = self.probe(digest="v0.1.5")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("SHA-256", result.stderr)
