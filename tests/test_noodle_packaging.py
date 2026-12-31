import json
from unittest import mock

from scripts import build_skills, codex_plugins
from tests.test_converter import ConverterFixture


class NoodlePackagingTests(ConverterFixture):
    def setUp(self) -> None:
        super().setUp()
        self.add_plugin("vendor-test", "vendor-test")
        self.authored = self.root.resolve() / "noodle-source"
        self.plugin = self.output / "codex-plugins/noodle"
        self.marketplace = self.root / "marketplace.json"
        self.document = self.authored / "SKILL.md"
        self.authored.mkdir()
        self.document.write_text(
            "---\nname: noodle\ndescription: Manage Noodle projects.\n"
            "disable-model-invocation: true\n---\n\n"
            "[Project helper](../../scripts/noodle_project.py)\n",
            encoding="utf-8",
        )
        for name in ("schedule", "execute", "todo"):
            skill = self.authored / "templates" / name / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text(f"# {name}\n", encoding="utf-8")
        self.backlog = self.authored / "templates/backlog.py"
        self.backlog.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        self.backlog.chmod(0o755)
        helper = self.authored / "scripts/noodle_project.py"
        helper.parent.mkdir()
        helper.write_text("# Project helper\n", encoding="utf-8")
        for name in ("noodle_delegation.py", "noodle_review_run.py"):
            (helper.parent / name).write_text("# Delegated review helper\n", encoding="utf-8")

    def build_noodle(self, *, include: bool = True) -> dict:
        with mock.patch.object(codex_plugins, "NOODLE_SOURCE", self.authored):
            build_skills.build(
                self.source, self.output, marketplace_output=self.marketplace,
                include_noodle=include,
            )
        return json.loads((self.output / "manifest.json").read_text(encoding="utf-8"))

    def test_catalog_registers_one_explicit_skill_and_keeps_templates_outside_skill_directory(self):
        stock = self.build_noodle(include=False)
        generated = self.build_noodle()
        self.assertEqual(generated["skills"], stock["skills"])
        for name, digest in stock["files"].items():
            self.assertEqual(generated["files"][name], digest)
        self.assertEqual(generated["codex_plugins"][:-1], stock["codex_plugins"])
        entry = generated["codex_plugins"][-1]
        self.assertEqual(entry["name"], "noodle")
        self.assertEqual(entry["skills"], ["noodle"])
        self.assertEqual(
            json.loads(self.marketplace.read_text(encoding="utf-8"))["plugins"][-1]["source"],
            {"source": "local", "path": "./skills/codex-plugins/noodle"},
        )
        self.assertEqual([path.name for path in (self.plugin / "skills").iterdir()], ["noodle"])
        self.assertIn(
            "allow_implicit_invocation: false",
            (self.plugin / "skills/noodle/agents/openai.yaml").read_text(encoding="utf-8"),
        )
        self.assertTrue((self.plugin / "templates/schedule/SKILL.md").is_file())
        self.assertIn("codex-plugins/noodle/templates/backlog.py", generated["executable_files"])
        build_skills.verify_generated_output(self.output)

    def test_rebuild_is_identical_and_content_or_executable_bit_changes_version(self):
        original = self.build_noodle()
        self.assertEqual(original, self.build_noodle())
        self.backlog.write_text("#!/usr/bin/env python3\n# new content\n", encoding="utf-8")
        content = self.build_noodle()
        self.assertNotEqual(original["codex_plugins"][-1]["version"], content["codex_plugins"][-1]["version"])
        self.backlog.chmod(0o644)
        permissions = self.build_noodle()
        self.assertNotEqual(content["codex_plugins"][-1]["version"], permissions["codex_plugins"][-1]["version"])

    def test_refuses_missing_or_symlinked_resources_before_activating_output(self):
        self.backlog.unlink()
        with self.assertRaisesRegex(ValueError, "missing Noodle package file"):
            self.build_noodle()
        self.assertFalse(self.output.exists())
        self.backlog.symlink_to(self.document)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.build_noodle()
        self.assertFalse(self.output.exists())

    def test_refuses_links_escaping_the_package(self):
        with self.document.open("a", encoding="utf-8") as stream:
            stream.write("[escaped](../../%2e%2e/other/SKILL.md)\n")
        with self.assertRaisesRegex(ValueError, "escaping Noodle reference"):
            self.build_noodle()
        self.assertFalse(self.output.exists())

    def test_refuses_symlink_above_authored_source_before_activating_output(self):
        source_parent = self.root.resolve() / "source-parent"
        source_parent.mkdir()
        original = self.authored.rename(source_parent / self.authored.name)
        alias = self.root.resolve() / "alias"
        alias.symlink_to(source_parent, target_is_directory=True)
        self.authored = alias / original.name
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.build_noodle()
        self.assertFalse(self.output.exists())

    def test_refuses_inline_frontmatter_separator_before_activating_output(self):
        document = self.document.read_text(encoding="utf-8")
        self.document.write_text(document.replace("true\n---\n", "true---\n"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "frontmatter"):
            self.build_noodle()
        self.assertFalse(self.output.exists())

    def test_verification_rejects_tampered_package_even_when_outer_checksums_match(self):
        generated = self.build_noodle()
        script = self.plugin / "templates/backlog.py"
        script.chmod(0o644)
        generated["executable_files"].remove("codex-plugins/noodle/templates/backlog.py")
        manifest = self.output / "manifest.json"
        manifest.write_text(json.dumps(generated), encoding="utf-8")
        (self.output / "manifest.sha256").write_text(
            build_skills.sha256_file(manifest) + "\n", encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "Noodle version does not match"):
            build_skills.verify_generated_output(self.output)
