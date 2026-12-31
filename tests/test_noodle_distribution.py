import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import build_noodle


class NoodleDistributionTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.source = self.root / "upstream"
        self.source.mkdir()
        self.git("init", "-q")
        tracked = self.source / "source.txt"
        tracked.write_text("upstream\n", encoding="utf-8")
        (self.source / "LICENSE").write_text("MIT License\nFixture\n")
        self.git("add", "source.txt", "LICENSE")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "Pinned source")
        self.pin = self.git("rev-parse", "HEAD")
        tracked.write_text("patched\n", encoding="utf-8")
        self.patch_path = self.root / "fixture.patch"
        self.patch_path.write_text(self.git("diff", "--full-index", "--", "source.txt") + "\n",
                                   encoding="utf-8")
        self.delegated_patch = self.root / "delegated.patch"
        subprocess.run(["/usr/bin/git", "add", "--", "source.txt"], cwd=self.source, check=True)
        tracked.write_text("delegated\n", encoding="utf-8")
        self.delegated_patch.write_text(self.git("diff", "--full-index", "--", "source.txt") + "\n",
                                        encoding="utf-8")
        tracked.write_text("dirty checkout\n", encoding="utf-8")
        self.module_cache = self.root / "modules"
        self.module_cache.mkdir()
        self.output = self.root / "dist"
        self.go = self.root / "go"
        self.go.write_text(
            '#!/bin/sh\n'
            'set -eu\n'
            'if [ "$1" = version ]; then\n'
            '  printf "go version go1.27.5 darwin/arm64\\n"\n'
            '  exit 0\n'
            'fi\n'
            '[ "$1" = build ] && [ "$2" = -trimpath ] && [ "$3" = -buildvcs=false ]\n'
            '[ "$4" = -o ] && [ "$6" = . ]\n'
            '[ "$(cat source.txt)" = delegated ]\n'
            '[ -f ui/dist/client/.gitkeep ] && [ ! -s ui/dist/client/.gitkeep ]\n'
            '[ "$GOPROXY" = off ] && [ "$GOTOOLCHAIN" = local ] && [ "$GOWORK" = off ]\n'
            '[ "$GOOS" = darwin ] && [ "$GOARCH" = arm64 ]\n'
            'printf "verified fake binary\\n" > "$5"\n'
            'chmod 755 "$5"\n',
            encoding="utf-8",
        )
        self.go.chmod(0o700)
        self.digest = hashlib.sha256(b"verified fake binary\n").hexdigest()
        self.patch_digest = hashlib.sha256(self.patch_path.read_bytes()).hexdigest()
        delegated_digest = hashlib.sha256(self.delegated_patch.read_bytes()).hexdigest()
        fixtures = patch.multiple(
            build_noodle, SOURCE_REVISION=self.pin, PATCH_PATH=self.patch_path,
            PATCH_SHA256=self.patch_digest, NOODLE_SHA256=self.digest,
            DELEGATED_PATCH_PATH=self.delegated_patch, DELEGATED_PATCH_SHA256=delegated_digest,
        )
        fixtures.start()
        self.addCleanup(fixtures.stop)

    def git(self, *args):
        return subprocess.check_output(
            ["/usr/bin/git", *args], cwd=self.source, text=True,
        ).rstrip("\n")

    def build(self):
        return build_noodle.build(self.source, self.go, self.module_cache, self.output)

    def test_build_uses_only_pinned_source_and_records_digests(self):
        self.build()
        self.assertEqual((self.output / "noodle").read_bytes(), b"verified fake binary\n")
        self.assertEqual((self.output / "LICENSE").read_text(), "MIT License\nFixture\n")
        self.assertEqual((self.source / "source.txt").read_text(), "dirty checkout\n")
        manifest = json.loads((self.output / "PROVENANCE.json").read_text())
        self.assertEqual(manifest["source_revision"], self.pin)
        self.assertEqual(manifest["patch_sha256"], self.patch_digest)
        self.assertEqual(manifest["delegated_patch_sha256"],
                         hashlib.sha256(self.delegated_patch.read_bytes()).hexdigest())
        self.assertEqual(manifest["sha256"], self.digest)
        self.assertEqual(manifest["platform"], "darwin/arm64")
        self.assertEqual(manifest["go_version"], "1.27.5")

    def test_wrong_patch_or_binary_never_publishes(self):
        with patch.object(build_noodle, "PATCH_SHA256", "0" * 64):
            with self.assertRaisesRegex(ValueError, "patch.*SHA-256"):
                self.build()
        self.assertFalse(self.output.exists())
        with patch.object(build_noodle, "NOODLE_SHA256", "0" * 64):
            with self.assertRaisesRegex(ValueError, "binary.*SHA-256"):
                self.build()
        self.assertFalse(self.output.exists())

    def test_existing_output_or_symlink_is_preserved(self):
        self.output.mkdir()
        marker = self.output / "keep.txt"
        marker.write_text("preserve")
        with self.assertRaisesRegex(ValueError, "output already exists"):
            self.build()
        self.assertEqual(marker.read_text(), "preserve")
        dangling = self.root / "dangling"
        dangling.symlink_to(self.root / "absent")
        with self.assertRaisesRegex(ValueError, "output already exists"):
            build_noodle.build(self.source, self.go, self.module_cache, dangling)
        self.assertTrue(dangling.is_symlink())

    def test_missing_pin_or_wrong_go_version_is_rejected(self):
        with patch.object(build_noodle, "SOURCE_REVISION", "0" * 40):
            with self.assertRaisesRegex(ValueError, "pinned Noodle source"):
                self.build()
        self.go.write_text('#!/bin/sh\nprintf "go version go1.26.0 darwin/arm64\\n"\n')
        with self.assertRaisesRegex(ValueError, "Go 1.27.5"):
            self.build()
        self.assertFalse(self.output.exists())

    def test_relative_destination_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "output.*absolute"):
            build_noodle.build(self.source, self.go, self.module_cache, Path("dist"))

    def test_output_inside_git_checkout_keeps_patch_application_isolated(self):
        self.output = self.source / "distribution"
        self.build()
        self.assertEqual((self.output / "noodle").read_bytes(), b"verified fake binary\n")
        self.assertEqual((self.source / "source.txt").read_text(), "dirty checkout\n")

    def test_replacement_commit_does_not_change_distribution_license(self):
        (self.source / "LICENSE").write_text("MIT License\nReplacement\n")
        self.git("add", "LICENSE")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "Replacement license")
        self.git("replace", self.pin, "HEAD")
        self.build()
        self.assertEqual((self.output / "LICENSE").read_text(), "MIT License\nFixture\n")

    def test_partial_clone_does_not_fetch_missing_blob(self):
        origin = self.root / "offline-origin"
        self.git("clone", "--quiet", "--no-hardlinks", str(self.source), str(origin))
        self.git("remote", "add", "origin", str(origin))
        self.git("config", "core.repositoryformatversion", "1")
        self.git("config", "extensions.partialclone", "origin")
        self.git("config", "remote.origin.promisor", "true")
        blob = self.git("rev-parse", f"{self.pin}:source.txt")
        (self.source / ".git/objects" / blob[:2] / blob[2:]).unlink()

        with self.assertRaisesRegex(ValueError, "pinned Noodle source"):
            self.build()

        self.assertFalse(self.output.exists())
        local = subprocess.run(
            ["/usr/bin/git", "cat-file", "-e", blob], cwd=self.source,
            env={"PATH": "/usr/bin:/bin", "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
            capture_output=True,
        )
        self.assertNotEqual(local.returncode, 0)
