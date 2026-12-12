#!/usr/bin/env python3
"""Report changes between two local poteto-skills distributions."""

import argparse
import hashlib
import itertools
import json
import os
import re
import stat
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


MARKETPLACE = ".agents/plugins/marketplace.json"
UPSTREAM = "https://github.com/cursor/plugins"
SHA = re.compile(r"[0-9a-f]{40}")
HOSTS = {"claude-code": "Claude Code", "codex": "Codex", "codex-plugins": "Codex plugin"}
CATEGORIES = ("Substantive", "Generated banner only", "Pinned link only")


@dataclass
class Snapshot:
    root: Path
    pin: str | None
    catalog: dict
    manifest: dict
    plugins: dict
    skills: dict

    @classmethod
    def read(cls, root, marketplace):
        manifest = read_json(root / "manifest.json")
        catalog = read_json(marketplace)
        skills = {
            f"{folder}/{entry['name']}": entry
            for entry in manifest.pop("skills")
            for folder in ("claude-code/skills", "codex")
        }
        plugins = {entry["name"]: entry for entry in manifest.pop("codex_plugins")}
        for name, entry in plugins.items():
            for skill in entry["skills"]:
                skills[f"codex-plugins/{name}/skills/{skill}"] = {}
        pin = manifest.pop("source_revision")
        for key in ("files", "executable_files", "skill_count"):
            manifest.pop(key, None)
        return cls(root, pin, catalog, manifest, plugins, skills)

    def owner(self, path):
        parts = PurePosixPath(path).parts
        host = HOSTS.get(parts[0], "Distribution")
        if parts[0] == "codex-plugins" and len(parts) > 1:
            name = parts[1]
            plugin = self.plugins.get(name, {})
            skill = parts[3] if len(parts) > 3 and parts[2] == "skills" else ""
            return name, plugin.get("variant", ""), skill, host
        relative = PurePosixPath(path)
        for parent in (relative, *relative.parents):
            entry = self.skills.get(str(parent))
            if entry:
                return entry["plugin"], "", entry["name"], host
        return "Distribution", "", "", host


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def fail(error):
    raise error


def files(root):
    for directory, dirs, names in os.walk(root, onerror=fail):
        parent = Path(directory)
        links = [name for name in dirs if (parent / name).is_symlink()]
        dirs[:] = [name for name in dirs if name not in links]
        for name in names + links:
            path = parent / name
            relative = path.relative_to(root).as_posix()
            if relative in ("manifest.json", "manifest.sha256"):
                continue
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                yield relative, ("link", os.readlink(path), False)
            elif stat.S_ISREG(mode):
                with path.open("rb") as file:
                    digest = hashlib.file_digest(file, "sha256").hexdigest()
                yield relative, ("file", digest, bool(mode & stat.S_IXUSR))
            else:
                yield relative, (stat.S_IFMT(mode), None, False)


def replace_banner(text, entry, host):
    if not entry:
        return text
    frontmatter = re.match(r"\A(---\n.*?\n---\n\n)", text, re.DOTALL)
    if not frontmatter:
        return text
    offset = frontmatter.end()
    banner = (
        f"> {host} compatibility: converted from Cursor plugin "
        f"`{entry['plugin']}` v{entry['plugin_version']}.\n"
    )
    if text.startswith(banner, offset):
        return text[:offset] + text[offset + len(banner):]
    return text


def replace_pin(text, pin):
    if not pin or not SHA.fullmatch(pin):
        return text
    pattern = rf"\]\(({re.escape(UPSTREAM)}/(?:blob|tree)/){pin}(/[^)\s]+)\)"
    return re.sub(pattern, r"](\1<source-pin>\2)", text)


def file_category(path, before, after, owner):
    if not path.endswith(".md") or owner[1] or not owner[2]:
        return "Substantive"
    try:
        old = (before.root / path).read_bytes().decode("utf-8")
        new = (after.root / path).read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return "Substantive"
    if PurePosixPath(path).name == "SKILL.md":
        parent = str(PurePosixPath(path).parent)
        old_entry, new_entry = (snapshot.skills.get(parent) for snapshot in (before, after))
        if owner[-1] == "Codex plugin" and not owner[1]:
            parent = f"codex/{owner[2]}"
            old_entry, new_entry = (snapshot.skills.get(parent) for snapshot in (before, after))
        host = "Codex" if owner[-1] == "Codex plugin" else owner[-1]
        old_body = replace_banner(old, old_entry, host)
        new_body = replace_banner(new, new_entry, host)
        if old_body != old and new_body != new and old_body == new_body:
            return "Generated banner only"
    if before.pin != after.pin:
        old_body = replace_pin(old, before.pin)
        new_body = replace_pin(new, after.pin)
        if old_body != old and new_body != new and old_body == new_body:
            return "Pinned link only"
    return "Substantive"


def inline(value):
    value = str(value).replace("\n", "\\n").replace("\r", "\\r")
    fence = "`" * (max((len(match) for match in re.findall(r"`+", value)), default=0) + 1)
    return f"{fence} {value} {fence}" if "`" in value else f"{fence}{value}{fence}"


def changed_fields(old, new):
    return sorted(key for key in old.keys() | new.keys() if old.get(key) != new.get(key))


def render(before, after):
    notes = defaultdict(list)
    changes = defaultdict(lambda: defaultdict(list))
    for path in sorted(before.skills.keys() | after.skills.keys()):
        if path not in before.skills:
            notes[after.owner(path)].append("Added Skill.")
        elif path not in after.skills:
            notes[before.owner(path)].append("Removed Skill.")
        else:
            old, new = before.skills[path], after.skills[path]
            if old.get("plugin") != new.get("plugin"):
                notes[before.owner(path)].append("Removed Skill.")
                notes[after.owner(path)].append("Added Skill.")
            for key in changed_fields(old, new):
                detail = ""
                if key in ("default_install", "explicit_only"):
                    detail = f" ({inline(old.get(key))} → {inline(new.get(key))})"
                notes[after.owner(path)].append(f"{inline(key)} changed{detail}.")

    old_catalog = {entry["name"]: entry for entry in before.catalog["plugins"]}
    new_catalog = {entry["name"]: entry for entry in after.catalog["plugins"]}
    for name in sorted(before.plugins.keys() | after.plugins.keys() | old_catalog.keys() | new_catalog.keys()):
        old, new = before.plugins.get(name, {}), after.plugins.get(name, {})
        owner = (name, (new or old).get("variant", ""), "", "Codex plugin")
        for key in changed_fields(old, new):
            if key != "skills":
                notes[owner].append(f"Plugin {inline(key)} changed.")
        if old_catalog.get(name) != new_catalog.get(name):
            notes[owner].append("Marketplace entry changed.")
    root_owner = ("Distribution", "", "", "Distribution")
    for key in changed_fields(before.catalog, after.catalog):
        if key != "plugins":
            notes[root_owner].append(f"Marketplace {inline(key)} changed.")
    for key in changed_fields(before.manifest, after.manifest):
        notes[root_owner].append(f"Manifest {inline(key)} changed.")

    old_files, new_files = dict(files(before.root)), dict(files(after.root))
    for path in sorted(old_files.keys() | new_files.keys()):
        old, new = old_files.get(path), new_files.get(path)
        if old == new:
            continue
        owner = (after if new else before).owner(path)
        category = "Substantive"
        if old is None or new is None:
            status = "added" if new else "removed"
        elif old[0] != new[0]:
            status = "file type changed"
        elif old[2] != new[2]:
            status = "executable bit changed" if old[1] == new[1] else "content and executable bit changed"
        else:
            status = "modified"
            if old[0] == "file":
                category = file_category(path, before, after, owner)
        changes[owner][category].append(f"{inline(path)} ({status})")

    pins = f"{inline(before.pin or 'unavailable')} → {inline(after.pin or 'unavailable')}"
    lines = ["# Skill upgrade impact", "", f"Upstream revisions {pins}"]
    owners = sorted(notes.keys() | changes.keys())
    if not owners and before.pin == after.pin:
        lines.extend(("", "No changes."))
    if changes:
        counts = [sum(len(group.get(category, ())) for group in changes.values())
                  for category in CATEGORIES]
        lines.extend(("", "## Changed files", ""))
        lines.extend(f"- {category} ({count})" for category, count in zip(CATEGORIES, counts))
        lines.extend(("", "## Plugin and host details"))
    elif owners:
        lines.extend(("", "## Plugin and host details"))
    for (plugin, variant), entries in itertools.groupby(owners, key=lambda owner: owner[:2]):
        lines.extend(("", f"### {plugin}" + (f" ({variant})" if variant else "")))
        for owner in entries:
            _, _, skill, host = owner
            lines.extend(("", f"#### {skill or 'Package files'} · {host}", ""))
            lines.extend(f"- {note}" for note in notes.get(owner, []))
            for category in CATEGORIES:
                paths = changes[owner].get(category, [])
                if paths:
                    lines.append(f"- {category} ({len(paths)})")
                    lines.extend(f"  - {path}" for path in paths)
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for side in ("before", "after"):
        parser.add_argument(side, metavar=side.upper(), type=Path, help="repository snapshot directory")
        parser.add_argument(f"--{side}-marketplace", type=Path, help="override catalog path")
        parser.add_argument(f"--{side}-skills", type=Path, help="override generated skills directory")
    args = parser.parse_args()
    try:
        before = Snapshot.read(args.before_skills or args.before / "skills",
                               args.before_marketplace or args.before / MARKETPLACE)
        after = Snapshot.read(args.after_skills or args.after / "skills",
                              args.after_marketplace or args.after / MARKETPLACE)
        print(render(before, after))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"error: {error}\n")


if __name__ == "__main__":
    main()
