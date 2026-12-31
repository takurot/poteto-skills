from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PERSONAL = ROOT / "skills-personal"
PLUGIN = "takurot-stack"
MARKETPLACE = "takurot-personal"
PERSONAL_SKILLS = {"setup-takurot", "takurot-mode"}
RESOURCES = ("checkout-trust.md", "checkout_trust.py")


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def skill_names(root: Path) -> set[str]:
    return {path.parent.name for path in root.glob("*/SKILL.md")}


def tree(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


class PersonalPackagingTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(prefix="poteto-personal-")
        self.addCleanup(directory.cleanup)
        self.temp = Path(directory.name)

    def build(self, output: Path, version: str = "0.1.0", *, check: bool = False,
              source: Path = PERSONAL) -> subprocess.CompletedProcess[str]:
        args = [sys.executable, str(source / "build.py"), "--version", version,
                "--output", str(output)]
        if check:
            args.append("--check")
        return subprocess.run(args, cwd=self.temp, capture_output=True, text=True, timeout=20)

    def assert_built(self, output: Path, version: str = "0.1.0", *,
                     check: bool = False) -> None:
        result = self.build(output, version, check=check)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_repeat_build_check_and_versioned_upgrade(self) -> None:
        first = self.temp / "first"
        second = self.temp / "second"
        upgrade = self.temp / "upgrade"
        self.assert_built(first)
        self.assert_built(second)
        original = tree(first)
        self.assertEqual(original, tree(second))
        self.assert_built(first, check=True)
        self.assertNotEqual(self.build(first, "0.1.1", check=True).returncode, 0)
        self.assertNotEqual(self.build(first).returncode, 0)
        self.assertEqual(tree(first), original)

        self.assert_built(upgrade, "0.1.1")
        self.assert_built(upgrade, "0.1.1", check=True)
        for host in ("claude", "codex"):
            manifest = upgrade / host / "plugins" / PLUGIN / f".{host}-plugin/plugin.json"
            with self.subTest(host=host):
                self.assertEqual(read_json(manifest)["version"], "0.1.1")
                self.assertEqual(read_json(manifest)["name"], PLUGIN)
        self.assertEqual(tree(first), original)

    def test_self_contained_personal_bundles_and_explicit_activation(self) -> None:
        output = self.temp / "bundle"
        self.assert_built(output)
        source_files = {f"{skill}/SKILL.md" for skill in PERSONAL_SKILLS}
        source_files.update(f"shared/{name}" for name in RESOURCES)
        expected_hashes = {
            name: hashlib.sha256((PERSONAL / "src" / name).read_bytes()).hexdigest()
            for name in source_files
        }
        vendor_marketplace = read_json(ROOT / ".agents/plugins/marketplace.json")
        self.assertNotEqual(vendor_marketplace["name"], MARKETPLACE)
        personal = [entry for entry in vendor_marketplace["plugins"] if entry["name"] == PLUGIN]
        self.assertEqual(len(personal), 1)
        self.assertEqual(personal[0]["source"], {
            "source": "local", "path": "./skills/codex-plugins/takurot-stack",
        })
        published = ROOT / personal[0]["source"]["path"]
        standalone = output / "codex/plugins" / PLUGIN
        published_files, standalone_files = tree(published), tree(standalone)
        for path in (".codex-plugin/plugin.json", "PROVENANCE.json"):
            actual = json.loads(published_files.pop(path))
            expected = json.loads(standalone_files.pop(path))
            self.assertRegex(actual.pop("version"), r"^0\.1\.0\+poteto\.[0-9a-f]{7}$")
            expected.pop("version")
            self.assertEqual(actual, expected)
        self.assertEqual(published_files, standalone_files)

        for host, catalog_path in (
            ("claude", ".claude-plugin/marketplace.json"),
            ("codex", ".agents/plugins/marketplace.json"),
        ):
            with self.subTest(host=host):
                host_root = output / host
                catalog = read_json(host_root / catalog_path)
                self.assertEqual(catalog["name"], MARKETPLACE)
                self.assertEqual([entry["name"] for entry in catalog["plugins"]], [PLUGIN])
                entry = catalog["plugins"][0]
                source = entry["source"]
                if host == "codex":
                    self.assertEqual(source["source"], "local")
                    source = source["path"]
                self.assertEqual(source, "./plugins/takurot-stack")
                plugin = (host_root / source).resolve(strict=True)
                self.assertTrue(plugin.is_relative_to(host_root.resolve()))
                manifest = read_json(plugin / f".{host}-plugin/plugin.json")
                self.assertEqual((manifest["name"], manifest["version"]), (PLUGIN, "0.1.0"))
                self.assertEqual((plugin / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes())
                self.assertEqual(manifest["license"], "MIT")
                provenance = read_json(plugin / "PROVENANCE.json")
                self.assertEqual(provenance["repository"], "https://github.com/takurot/poteto-skills")
                self.assertEqual(provenance["source"], "skills-personal/src")
                self.assertEqual(provenance["version"], manifest["version"])
                runtime = {
                    "autonomy.py", "autonomy_checkout.py", "autonomy_ci.py",
                    "autonomy_codex.py", "autonomy_github.py", "autonomy_runner.py",
                } if host == "codex" else set()
                self.assertEqual(set(tree(plugin / "runtime")), runtime)
                runtime_hashes = {
                    f"shared/{name}": hashlib.sha256((plugin / "runtime" / name).read_bytes()).hexdigest()
                    for name in runtime
                }
                self.assertEqual(provenance["sha256"], {**expected_hashes, **runtime_hashes})
                self.assertEqual(skill_names(plugin / "skills"), PERSONAL_SKILLS)
                self.assertFalse(any(path.is_symlink() for path in host_root.rglob("*")))

                for name in PERSONAL_SKILLS:
                    skill = plugin / "skills" / name
                    document = (skill / "SKILL.md").read_text(encoding="utf-8")
                    frontmatter = document.split("---", 2)[1].splitlines()
                    self.assertIn(f"name: {name}", frontmatter)
                    self.assertIn("disable-model-invocation: true", frontmatter)
                    self.assertIn("](references/checkout-trust.md)", document)
                    self.assertNotIn("../shared/", document)
                    for resource in RESOURCES:
                        self.assertEqual((skill / "references" / resource).read_bytes(),
                                         (PERSONAL / "src/shared" / resource).read_bytes())
                    if host == "codex":
                        self.assertIn("allow_implicit_invocation: false",
                                      (skill / "agents/openai.yaml").read_text(encoding="utf-8"))

    def test_missing_and_symlinked_resources_fail_without_output(self) -> None:
        project = self.temp / "checkout"
        project.mkdir()
        shutil.copy2(ROOT / "LICENSE", project / "LICENSE")
        source = project / "skills-personal"
        shutil.copytree(PERSONAL, source)
        resource = source / "src/shared/checkout-trust.md"
        external = self.temp / "external.md"
        shutil.copy2(resource, external)
        resource.unlink()
        output = self.temp / "bundle"

        result = self.build(output, source=source)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing personal sources", result.stderr)
        self.assertFalse(output.exists())

        resource.symlink_to(external)
        result = self.build(output, source=source)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsupported bundle path", result.stderr)
        self.assertFalse(output.exists())

        resource.unlink()
        resource.write_bytes(external.read_bytes() + b"\n[escaping](../../../LICENSE)\n")
        result = self.build(output, source=source)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("escaping reference", result.stderr)
        self.assertFalse(output.exists())


class VendorIndependenceTests(unittest.TestCase):
    def test_named_flat_list_default_and_hook_sets(self) -> None:
        vendor = ROOT / "skills"
        manifest = read_json(vendor / "manifest.json")
        catalog = read_json(ROOT / ".agents/plugins/marketplace.json")
        converted = {entry["name"] for entry in manifest["skills"]}
        defaults = {entry["name"] for entry in manifest["skills"] if entry["default_install"]}
        experimental = {entry["name"] for entry in manifest["skills"] if entry["experimental"]}
        self.assertEqual(converted - defaults, experimental)
        self.assertIn("docs-canvas", experimental)
        self.assertTrue(converted.isdisjoint(PERSONAL_SKILLS))
        self.assertEqual(skill_names(vendor / "claude-code/skills"), converted)
        self.assertEqual(skill_names(vendor / "codex"), converted)

        installer = ["bash", str(ROOT / "install.sh")]
        with tempfile.TemporaryDirectory(prefix="poteto-vendor-default-") as directory:
            fixture = Path(directory)
            home = fixture / "home"
            home.mkdir()
            project = fixture / "project"
            project.mkdir()
            env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
            listed = subprocess.run([*installer, "--list"], cwd=project, env=env,
                                    check=True, capture_output=True, text=True, timeout=20)
            self.assertEqual(Counter(listed.stdout.splitlines()), Counter(converted))
            installed = subprocess.run(
                [*installer, "--target", "both", "--scope", "project", "--project-dir", str(project)],
                cwd=project, env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
            for destination in (".claude/skills", ".agents/skills"):
                self.assertEqual(skill_names(project / destination), defaults)

        catalog_paths = {entry["name"]: ROOT / entry["source"]["path"]
                         for entry in catalog["plugins"]}
        inventory = {entry["name"]: entry for entry in manifest["codex_plugins"]}
        self.assertEqual(catalog_paths.keys(), inventory.keys())
        ordinary = Counter()
        variant_plugins = set()
        for name, entry in inventory.items():
            plugin = catalog_paths[name]
            members = skill_names(plugin / "skills")
            with self.subTest(plugin=name):
                self.assertEqual(members, set(entry["skills"]))
                if entry.get("variant") == "hooks":
                    variant_plugins.add(name)
                    self.assertEqual(members, skill_names(ROOT / "scripts/codex_hooks/skills"))
                    self.assertTrue(members <= defaults)
                    self.assertTrue((plugin / ".codex-plugin/plugin.json").is_file())
                    self.assertFalse((plugin / "plugin.json").exists())
                elif entry.get("variant") == "personal":
                    self.assertEqual(name, PLUGIN)
                    self.assertEqual(members, PERSONAL_SKILLS)
                    self.assertTrue(members.isdisjoint(converted))
                elif entry.get("variant") == "noodle":
                    self.assertEqual(name, "noodle")
                    self.assertEqual(members, {"noodle"})
                    self.assertTrue(members.isdisjoint(converted))
                else:
                    ordinary.update(members)
        self.assertEqual(variant_plugins, {"codex-hooks"})
        self.assertEqual(ordinary, Counter(defaults))


if __name__ == "__main__":
    unittest.main()
