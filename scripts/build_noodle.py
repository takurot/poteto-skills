"""Build the pinned sandboxed Noodle distribution from local source and modules."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tarfile
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SOURCE_REPOSITORY = "https://github.com/poteto/noodle"
SOURCE_REVISION = "eaa1d5cce36f73e33e81d4855bb2fc47e33d0b24"
PATCH_PATH = ROOT / "docs/evidence/issue-85-noodle-v0.1.5.patch"
PATCH_SHA256 = "c415311fdbe85e076ba1788015e0e868d82a6c00dcdb784571d03926e126ce07"
DELEGATED_PATCH_PATH = ROOT / "docs/evidence/issue-90-noodle.patch"
DELEGATED_PATCH_SHA256 = "407df0774982f36e164e6014f76c9d52d4cb9a7c7c4ffaaf5fafb2e24023f6ca"
NOODLE_SHA256 = "ec6f3733d804132e35c26c25f462aef666f55472920fec53f2ae6b41040d7138"
GO_VERSION = "1.27.5"
PLATFORM = "darwin/arm64"
BUILD_FLAGS = ("-trimpath", "-buildvcs=false")


def run(command, *, cwd, env, message, stdout=subprocess.PIPE) -> bytes:
    try:
        result = subprocess.run(
            command, cwd=cwd, env=env, check=True, stdin=subprocess.DEVNULL,
            stdout=stdout, stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError(message) from error
    return result.stdout


def build(source: Path, go: Path, module_cache: Path, output: Path) -> None:
    if not output.is_absolute():
        raise ValueError("output must be an absolute path")
    if output.exists() or output.is_symlink():
        raise ValueError("output already exists")
    if not output.parent.is_dir():
        raise ValueError("output parent must already be a directory")
    if not source.is_absolute() or not source.is_dir():
        raise ValueError("source must be an absolute path to a local Git checkout")
    if not go.is_absolute() or not go.is_file() or not os.access(go, os.X_OK):
        raise ValueError("Go must be an absolute path to an executable")
    if not module_cache.is_absolute() or not module_cache.is_dir():
        raise ValueError("module cache must be an absolute path to an existing directory")

    patches = []
    for path, expected in ((PATCH_PATH, PATCH_SHA256), (DELEGATED_PATCH_PATH, DELEGATED_PATCH_SHA256)):
        contents = path.read_bytes()
        if hashlib.sha256(contents).hexdigest() != expected:
            raise ValueError("Noodle patch SHA-256 mismatch")
        patches.append(contents)

    with TemporaryDirectory(prefix=".noodle-build-", dir=output.parent) as scratch:
        temp = Path(scratch)
        home = temp / "home"
        home.mkdir()
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(home),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_ALLOW_PROTOCOL": "",
            "GOENV": "off",
            "GOWORK": "off",
            "GOTOOLCHAIN": "local",
            "GOPROXY": "off",
            "GOSUMDB": "off",
            "GOTELEMETRY": "off",
            "GOCACHE": str(temp / "cache"),
            "GOMODCACHE": str(module_cache),
            "GOOS": "darwin",
            "GOARCH": "arm64",
        }
        version = run([go, "version"], cwd=home, env=env, message="could not run the Go tool")
        if version.strip() != f"go version go{GO_VERSION} {PLATFORM}".encode():
            raise ValueError(f"expected Go {GO_VERSION} on {PLATFORM}")
        archive = temp / "source.tar"
        with archive.open("wb") as stream:
            run(
                ["/usr/bin/git", "archive", "--format=tar", SOURCE_REVISION],
                cwd=source, env=env, stdout=stream,
                message="could not archive the pinned Noodle source from the local checkout",
            )
        checkout = temp / "source"
        checkout.mkdir()
        with tarfile.open(archive, "r:") as contents:
            contents.extractall(checkout, filter="data")
        license_file = checkout / "LICENSE"
        if (not stat.S_ISREG(license_file.lstat().st_mode)
                or not license_file.read_bytes().startswith(b"MIT License")):
            raise ValueError("pinned Noodle source must provide the MIT license")
        local_patch = temp / "noodle.patch"
        ceiling = str(temp.resolve())
        if os.pathsep in ceiling:
            raise ValueError("output parent path contains Git ceiling separator")
        for contents in patches:
            local_patch.write_bytes(contents)
            run(
                ["/usr/bin/git", "apply", "--", local_patch], cwd=checkout,
                env={**env, "GIT_CEILING_DIRECTORIES": ceiling},
                message="could not apply the pinned Noodle patch",
            )
        embed = checkout / "ui/dist/client/.gitkeep"
        embed.parent.mkdir(parents=True, exist_ok=True)
        with embed.open("xb"):
            pass

        binary = temp / "noodle"
        run(
            [go, "build", *BUILD_FLAGS, "-o", binary, "."], cwd=checkout, env=env,
            message="Noodle build failed with the local module cache",
        )
        if not stat.S_ISREG(binary.lstat().st_mode) or not os.access(binary, os.X_OK):
            raise ValueError("Noodle build did not produce a regular executable")
        with binary.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != NOODLE_SHA256:
            raise ValueError("Noodle binary SHA-256 mismatch")
        provenance = temp / "PROVENANCE.json"
        provenance.write_text(json.dumps({
            "source_repository": SOURCE_REPOSITORY,
            "source_revision": SOURCE_REVISION,
            "patch_sha256": PATCH_SHA256,
            "delegated_patch_sha256": DELEGATED_PATCH_SHA256,
            "sha256": digest,
            "platform": PLATFORM,
            "go_version": GO_VERSION,
            "build_flags": list(BUILD_FLAGS),
        }, indent=2) + "\n", encoding="utf-8")

        # Reserve the new destination exclusively and publish the manifest last.
        output.mkdir(mode=0o700)
        published = []
        try:
            for path in (binary, license_file, provenance):
                target = output / path.name
                os.link(path, target)
                published.append(target)
        except OSError:
            for path in published:
                path.unlink()
            output.rmdir()
            raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="local Git checkout")
    parser.add_argument("--go", type=Path, required=True, help="Go 1.27.5 executable")
    parser.add_argument("--module-cache", type=Path, required=True, help="prepopulated module cache")
    parser.add_argument("--output", type=Path, required=True, help="new distribution directory")
    args = parser.parse_args()
    try:
        build(args.source, args.go, args.module_cache, args.output)
    except (OSError, ValueError, tarfile.TarError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
