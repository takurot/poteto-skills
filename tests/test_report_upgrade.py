import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/report_upgrade.py"
OLD_PIN, NEW_PIN = "a" * 40, "b" * 40


class UpgradeReportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    @staticmethod
    def write(root, path, content):
        path = root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def snapshot(self, name, pin, version="1", extra=False):
        root = self.root / name
        skills = [
            dict(name="alpha", plugin="pstack", plugin_version=version,
                 default_install=True, explicit_only=False),
            dict(name="beta", plugin="other", plugin_version="1",
                 default_install=not extra, explicit_only=extra),
        ]
        skills.append(dict(name="new" if extra else "old", plugin="other", plugin_version="1",
                           default_install=True, explicit_only=False))
        variants = [
            dict(name="pstack", skills=["alpha"], version="1"),
            dict(name="codex-hooks", skills=["alpha"], version="1", variant="hooks"),
            dict(name="takurot-stack", skills=["mode"], version="1", variant="personal"),
        ]
        self.write(root, "skills/manifest.json", json.dumps(dict(
            source_revision=pin, skills=skills, codex_plugins=variants,
        )))
        self.write(root, ".agents/plugins/marketplace.json", json.dumps(dict(
            name="test", plugins=[dict(name=item["name"]) for item in variants],
        )))
        for item in skills:
            for host, directory in (("Claude Code", "claude-code/skills"), ("Codex", "codex")):
                skill = item["name"]
                self.write(root, f"skills/{directory}/{skill}/SKILL.md",
                           f"---\nname: {skill}\n---\n\n"
                           f"> {host} compatibility: converted from Cursor plugin "
                           f"`{item['plugin']}` v{item['plugin_version']}.\n\n"
                           f"Content.\n")
        for item in variants:
            self.write(root, f"skills/codex-plugins/{item['name']}/skills/{item['skills'][0]}/SKILL.md",
                       "Content.\n")
        return root

    def report(self, before, after, *args):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(before), str(after), *args],
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_identical_roots_report_no_changes(self):
        report = self.report(self.snapshot("before", OLD_PIN), self.snapshot("after", OLD_PIN))
        self.assertIn("No changes.", report)

    def test_distinguishes_pin_banner_and_substantive_changes(self):
        before = self.snapshot("before", OLD_PIN)
        after = self.snapshot("after", NEW_PIN, version="2", extra=True)
        for root, pin in ((before, OLD_PIN), (after, NEW_PIN)):
            url = f"https://github.com/cursor/plugins/blob/{pin}/other/README.md#help"
            self.write(root, "skills/codex/beta/guide.md", f"[Read]({url})\n")
            self.write(root, "skills/codex/beta/mixed.md",
                       f"[Read]({url})\n{root.name}\n")
            self.write(root, "skills/codex/beta/unclassified.txt", str(pin))
            launcher = self.write(root, "skills/codex/beta/run.sh", "#!/bin/sh\n")
            launcher.chmod(0o755 if root == before else 0o644)
            self.write(root, "skills/codex-plugins/codex-hooks/hooks/stop.py", root.name)
            self.write(root, "skills/codex-plugins/takurot-stack/skills/mode/runtime.py", root.name)
            self.write(root, "skills/misc", root.name)
        report = self.report(before, after)
        self.assertEqual(report, self.report(before, after))
        self.assertIn(OLD_PIN, report)
        self.assertIn(NEW_PIN, report)
        self.assertIn("### pstack", report)
        self.assertIn("### other\n\n#### beta · Claude Code", report)
        self.assertIn("### codex-hooks (hooks)", report)
        self.assertIn("### takurot-stack (personal)", report)
        self.assertIn("- Added Skill.", report)
        self.assertIn("- Removed Skill.", report)
        self.assertIn("default_install` changed (`True` → `False`)", report)
        self.assertIn("explicit_only` changed (`False` → `True`)", report)
        self.assertIn("Generated banner only (2)", report)
        self.assertIn("Pinned link only (1)", report)
        for path in ("codex/beta/guide.md", "codex/beta/mixed.md", "codex/beta/unclassified.txt",
                     "codex/beta/run.sh", "codex-plugins/codex-hooks/hooks/stop.py",
                     "codex-plugins/takurot-stack/skills/mode/runtime.py", "misc"):
            self.assertIn(f"`{path}`", report)
        self.assertIn("executable bit changed", report)
        self.assertIn("Substantive (3)\n"
                      "  - `codex/beta/mixed.md`", report)
        self.assertIn("Pinned link only (1)\n"
                      "  - `codex/beta/guide.md`", report)

    def test_banner_and_pin_changed_together_are_substantive(self):
        before = self.snapshot("before", OLD_PIN)
        after = self.snapshot("after", NEW_PIN, version="2")
        path = "codex/alpha/SKILL.md"
        for root, pin in ((before, OLD_PIN), (after, NEW_PIN)):
            skill = root / "skills" / path
            with skill.open("a", encoding="utf-8") as file:
                file.write(f"[Guide](https://github.com/cursor/plugins/tree/{pin}/pstack)\n")
        report = self.report(before, after)
        self.assertIn(f"Substantive (1)\n  - `{path}` (modified)", report)

    def test_custom_marketplace_paths_and_catalog_only_change(self):
        before = self.snapshot("before", OLD_PIN)
        after = self.snapshot("after", OLD_PIN)
        markets = [self.write(root, "market.json", json.dumps(dict(
            name="test", plugins=[dict(name="pstack", category=root.name)],
        ))) for root in (before, after)]
        report = self.report(before, after, "--before-marketplace", str(markets[0]),
                             "--after-marketplace", str(markets[1]))
        self.assertIn("Marketplace entry changed.", report)
        self.assertNotIn("No changes.", report)


if __name__ == "__main__":
    unittest.main()
