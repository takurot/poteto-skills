"""Remote publication checks for immutable GitHub Actions workflow sources."""

import importlib
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills-personal" / "src" / "shared"))
try:
    ci = importlib.import_module("autonomy_ci")
finally:
    sys.path.pop(0)

COMMIT = "1" * 40
WORKFLOW = ".github/workflows/ci.yml"
ALLOWED = """\
name: Validate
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
"""


class Tree:
    def __init__(self, files):
        self.content = files
        self.reads = []

    def files(self, commit):
        if commit != COMMIT:
            raise AssertionError("must inspect the selected commit")
        return self.content

    def read(self, path, commit):
        if commit != COMMIT:
            raise AssertionError("must read the selected commit")
        self.reads.append(path)
        return self.content[path]


class CIWorkflowTests(unittest.TestCase):
    def test_all_workflows_at_exact_commit_are_checked(self):
        extra = ".github/workflows/second.yaml"
        tree = Tree({WORKFLOW: ALLOWED, extra: ALLOWED, ".github/workflows/README.md": "notes"})
        ci.verify_ci_workflows(tree, COMMIT)
        self.assertCountEqual(tree.reads, [WORKFLOW, extra])

    def test_unverified_or_privileged_workflow_blocks(self):
        variants = {
            "privileged trigger": ALLOWED.replace("pull_request", "pull_request_target"),
            "content token": ALLOWED.replace("permissions: {}", "permissions: {contents: read}"),
            "job token": ALLOWED.replace("    steps:", "    permissions: {contents: write}\n    steps:"),
            "checkout action": ALLOWED.replace(
                "- run: python3 -m unittest",
                "- uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683",
            ),
            "checkout ref override": ALLOWED.replace('"$GITHUB_SHA"', "refs/heads/main"),
            "checkout destination override": ALLOWED.replace("takurot/poteto-skills", "other/repo"),
            "expression": ALLOWED.replace("python3 -m unittest", "echo ${{ github.token }}"),
            "escaped expression": ALLOWED.replace("python3 -m unittest", r'"echo \x24{{ github.token }}"'),
            "alternate runner": ALLOWED.replace("ubuntu-latest", "self-hosted"),
            "environment": ALLOWED.replace("    steps:", "    environment: Deploy\n    steps:"),
            "duplicate permissions": ALLOWED.replace("permissions: {}", "permissions: {contents: read}\npermissions: {}"),
            "aliases": ALLOWED.replace("ubuntu-latest", "&runner ubuntu-latest"),
            "multiple documents": ALLOWED + "---\nfoo: bar\n",
        }
        for name, workflow in variants.items():
            with self.subTest(name=name), self.assertRaises(ci.UnsafeCI):
                ci.verify_ci_workflows(Tree({WORKFLOW: ALLOWED, ".github/workflows/other.yml": workflow}), COMMIT)

    def test_missing_or_ambiguous_workflow_location_blocks(self):
        for files in ({}, {".github/workflows/README.md": "notes"},
                      {".github/workflows/subdir/ci.yml": ALLOWED},
                      {WORKFLOW: ALLOWED, ".Github/workflows/extra.yml": ALLOWED}):
            with self.subTest(files=list(files)), self.assertRaises(ci.UnsafeCI):
                ci.verify_ci_workflows(Tree(files), COMMIT)
