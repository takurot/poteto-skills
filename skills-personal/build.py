#!/usr/bin/env python3
"""Build standalone Claude Code and Codex bundles for takurot-stack."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "src"
PLUGIN = "takurot-stack"
MARKETPLACE = "takurot-personal"
SKILLS = ("setup-takurot", "takurot-mode")
RESOURCES = ("checkout-trust.md", "checkout_trust.py")
CODEX_RUNTIME = (
    "autonomy.py", "autonomy_checkout.py", "autonomy_ci.py", "autonomy_codex.py",
    "autonomy_github.py", "autonomy_runner.py",
)
DESCRIPTION = "Explicit poteto-skills workflow and read-only readiness."
REPOSITORY = "https://github.com/takurot/poteto-skills"
AUTHOR = {"name": "poteto-skills contributors"}
SOURCE_PATH = "./plugins/takurot-stack"
TRUST_LINK = "../shared/checkout-trust.md"
VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")


def paths(root: Path) -> dict[str, Path]:
    if not root.is_dir() or root.is_symlink():
        raise ValueError(f"expected a real directory: {root}")
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError(f"unsupported bundle path: {path}")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = path
    return result


def verify_links(root: Path) -> None:
    for markdown in root.rglob("*.md"):
        for target in re.findall(r"\]\(([^)]+)\)", markdown.read_text(encoding="utf-8")):
            url = urlsplit(target)
            if url.scheme in {"https", "http"} or not url.path and not url.netloc:
                continue
            relative = Path(unquote(url.path))
            resolved = (markdown.parent / relative).resolve()
            if (url.scheme or url.netloc or relative.is_absolute() or
                    not resolved.is_relative_to(root) or not resolved.is_file()):
                raise ValueError(f"missing or escaping reference in {markdown.name}: {target}")


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def build(output: Path, version: str) -> None:
    available = paths(SOURCE)
    use = {f"{name}/SKILL.md" for name in SKILLS}
    use.update(f"shared/{name}" for name in (*RESOURCES, *CODEX_RUNTIME))
    if missing := use - available.keys():
        raise ValueError(f"missing personal sources: {', '.join(sorted(missing))}")
    source = {name: available[name].read_bytes() for name in sorted(use)}
    license_path = ROOT.parent / "LICENSE"
    if not license_path.is_file() or license_path.is_symlink():
        raise ValueError("the repository LICENSE must be a regular file")
    license_bytes = license_path.read_bytes()
    if not license_bytes.startswith(b"MIT License\n"):
        raise ValueError("expected the repository MIT license")

    identity = {"name": PLUGIN, "description": DESCRIPTION, "author": AUTHOR,
                "version": version, "repository": REPOSITORY, "license": "MIT"}
    provenance = {"repository": REPOSITORY, "source": "skills-personal/src",
                  "version": version,
                  "sha256": {p: hashlib.sha256(source[p]).hexdigest() for p in sorted(use)}}

    for host in ("claude", "codex"):
        host_root = output / host
        plugin = host_root / SOURCE_PATH
        catalog = {"name": MARKETPLACE, "owner": AUTHOR}
        if host == "claude":
            entry = {"name": PLUGIN, "version": version, "source": SOURCE_PATH}
            write_json(host_root / ".claude-plugin/marketplace.json",
                       {**catalog, "metadata": {"description": DESCRIPTION}, "plugins": [entry]})
            write_json(plugin / ".claude-plugin/plugin.json", identity)
        else:
            entry = {"name": PLUGIN, "source": {"source": "local", "path": SOURCE_PATH},
                     "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                     "category": "Developer Tools"}
            write_json(host_root / ".agents/plugins/marketplace.json", {**catalog, "plugins": [entry]})
            write_json(plugin / ".codex-plugin/plugin.json", {**identity, "skills": "./skills/"})

        (plugin / "LICENSE").write_bytes(license_bytes)
        if host == "codex":
            runtime = plugin / "runtime"
            runtime.mkdir()
            for name in CODEX_RUNTIME:
                (runtime / name).write_bytes(source[f"shared/{name}"])
        write_json(plugin / "PROVENANCE.json", {
            **provenance,
            "sha256": {path: value for path, value in provenance["sha256"].items()
                       if host == "codex" or path.removeprefix("shared/") not in CODEX_RUNTIME},
        })
        for name in SKILLS:
            skill = plugin / "skills" / name
            (skill / "references").mkdir(parents=True)
            markdown = source[f"{name}/SKILL.md"].decode("utf-8")
            frontmatter = markdown.split("---\n", 2)
            if len(frontmatter) != 3 or frontmatter[0]:
                raise ValueError(f"missing frontmatter: {name}")
            fields = frontmatter[1].splitlines()
            if (len(fields) != 3 or fields[0] != f"name: {name}" or
                    not fields[1].startswith("description: ") or
                    fields[2] != "disable-model-invocation: true" or
                    markdown.count(TRUST_LINK) != 1):
                raise ValueError(f"invalid name, activation policy, or trust link: {name}")
            (skill / "SKILL.md").write_text(markdown.replace(TRUST_LINK, "references/checkout-trust.md"),
                                          encoding="utf-8")
            for resource in RESOURCES:
                (skill / "references" / resource).write_bytes(source[f"shared/{resource}"])
            verify_links(skill)
            if host == "codex":
                agents = skill / "agents"
                agents.mkdir()
                (agents / "openai.yaml").write_text(
                    "policy:\n  allow_implicit_invocation: false\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True, help="plugin version (MAJOR.MINOR.PATCH)")
    parser.add_argument("--output", required=True, type=Path, help="standalone destination directory")
    parser.add_argument("--check", action="store_true", help="compare an existing bundle with a fresh build")
    args = parser.parse_args()
    if not VERSION.fullmatch(args.version):
        parser.error("--version must be MAJOR.MINOR.PATCH")
    output = args.output.absolute()
    if output.is_symlink():
        parser.error("output must not be a symlink")
    output = output.resolve()
    vendor = (ROOT.parent / "skills", ROOT.parent / ".agents")
    if any(output == path or path in output.parents for path in (*vendor, SOURCE)):
        parser.error("use a standalone output outside vendor and source trees")
    try:
        if not args.check and output.exists():
            raise ValueError("output already exists; choose a new build directory")
        with TemporaryDirectory(dir=output.parent, prefix=".takurot-stack-") as tmp:
            rebuilt = Path(tmp) / "bundle"
            build(rebuilt, args.version)
            if args.check:
                current = paths(output)
                expected = paths(rebuilt)
                if current.keys() != expected.keys() or any(
                        current[key].read_bytes() != expected[key].read_bytes() for key in expected):
                    raise ValueError("bundle differs from the requested personal build")
            else:
                rebuilt.rename(output)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
