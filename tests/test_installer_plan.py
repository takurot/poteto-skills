import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


INSTALLER = Path(__file__).resolve().parents[1] / "install.sh"


class DependencyPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.project = Path(root.name) / "empty project"
        self.project.mkdir()
        self.bin = Path(root.name) / "bin"
        self.bin.mkdir()
        # Only the installer bootstrap utility is available. No network clients.
        (self.bin / "dirname").symlink_to(shutil.which("dirname"))

    def plan(self, *args: str, target: str = "codex") -> str:
        def snapshot():
            return {
                p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                for p in [self.project, *self.project.rglob("*")]
            }

        before = snapshot()
        result = subprocess.run(
            ["/bin/bash", str(INSTALLER), "--scope", "project", "--project-dir",
             str(self.project), "--target", target, "--plan", *args],
            env={**os.environ, "PATH": str(self.bin)},
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(snapshot(), before)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return result.stdout

    def seed(self, host: str, *names: str) -> None:
        for name in names:
            path = self.project / host / "skills" / name
            path.mkdir(parents=True)
            (path / "SKILL.md").write_text("fixture")

    def test_empty_project_and_explicit_selection(self) -> None:
        output = self.plan("--skill", "dyl-mode", "--skill", "setup-pstack", "--force")
        self.assertIn("codex dyl-mode selected", output)
        self.assertIn("pstack/setup-pstack selected", output)
        self.assertIn("pstack/poteto-mode missing", output)
        self.assertIn("cursor-team-kit/control-ui missing", output)
        self.assertIn("--skill control-ui", output)
        self.assertIn("named agents unverified", output)

    def test_partial_installation_is_host_specific(self) -> None:
        self.seed(".agents", "control-ui")
        self.seed(".claude", "poteto-mode")
        (self.project / ".claude/skills/control-ui").mkdir()
        output = self.plan("--skill", "dyl-mode", target="both")
        self.assertIn("codex cursor-team-kit/control-ui present", output)
        self.assertIn("claude-code cursor-team-kit/control-ui unknown", output)
        self.assertIn("claude-code pstack/poteto-mode present", output)
        self.assertIn("codex pstack/poteto-mode missing", output)

    def test_complete_reviewed_set(self) -> None:
        self.seed(".claude", "setup-pstack", "poteto-mode", "bro", "unslop",
                  "control-ui", "control-cli", "verify-this", "deslop", "principle-the-algorithm")
        output = self.plan("--skill", "dyl-mode", target="claude")
        self.assertNotIn(" missing", output)
        self.assertIn("claude-code cursor-team-kit/deslop present", output)
        self.assertIn("tools and named agents unverified", output)

    def test_unreviewed_skill(self) -> None:
        output = self.plan("--skill", "tdd")
        self.assertIn("codex tdd selected", output)
        self.assertIn("requirements unknown", output)
        self.assertNotIn("pstack/", output)
