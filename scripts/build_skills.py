#!/usr/bin/env python3
"""Build Claude Code and Codex skill distributions from Cursor plugins."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from stat import S_IXUSR

import yaml

try:
    from scripts import codex_plugins
except ImportError:  # run as a script from the scripts directory
    import codex_plugins

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "ref" / "plugins"
DEFAULT_OUTPUT = ROOT / "skills"
UPSTREAM_REPOSITORY = "https://github.com/cursor/plugins"
DEFAULT_MARKETPLACE = ROOT / ".agents" / "plugins" / "marketplace.json"
ALLOWED_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SUPPORTED_FRONTMATTER_FIELDS = {
    "name",
    "description",
    "disable-model-invocation",
    "icon",
    "color",
    "mode",
    "reminder",
    "paths",
    "model",
    "readonly",
    "is_background",
    "license",
    "compatibility",
}

# These duplicate skills are either identical or have a more self-contained copy.
PREFERRED_DUPLICATES = {
    "pr-review-canvas": "cursor-team-kit/skills/pr-review-canvas/SKILL.md",
    "thermo-nuclear-code-quality-review": (
        "thermos/skills/thermo-nuclear-code-quality-review/SKILL.md"
    ),
}

EXPERIMENTAL_SKILLS = {"docs-canvas"}

SERVICE_GUIDES = {
    ("prosocial", "personalize-with-prosocial"): "personalize-with-prosocial.md",
    ("x-money", "x-money-guide"): "x-money-guide.md",
}

DOCS_CANVAS_SMOKE_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Docs Canvas smoke example</title>
  <style>
    body { font: 16px/1.5 system-ui, sans-serif; margin: 0 auto; max-width: 72rem; padding: 2rem; }
    nav { position: sticky; top: 0; background: white; padding: 0.75rem 0; }
    nav a { margin-right: 1rem; }
    pre { overflow: auto; padding: 1rem; background: #f4f4f5; }
    svg { max-width: 100%; height: auto; }
  </style>
</head>
<body>
  <header id="overview"><h1>Service documentation</h1><p>Standalone smoke artifact.</p></header>
  <nav aria-label="Documentation sections">
    <a href="#overview">Overview</a>
    <a href="#example">Code</a>
    <a href="#architecture">Architecture</a>
    <a href="#references">References</a>
  </nav>
  <main>
    <section id="example"><h2>Code</h2><pre><code>curl https://api.example.test/health</code></pre></section>
    <section id="architecture">
      <h2>Architecture</h2>
      <svg viewBox="0 0 420 100" role="img" aria-label="Client calls API">
        <rect x="10" y="20" width="120" height="50"></rect>
        <path d="M130 45 H285"></path>
        <rect x="285" y="20" width="120" height="50"></rect>
        <text x="35" y="52">Client</text><text x="325" y="52">API</text>
      </svg>
      <p>See the <a href="#references">source references</a>.</p>
    </section>
    <section id="references"><h2>References</h2><ul><li><code>src/api.ts</code></li></ul></section>
  </main>
</body>
</html>
"""

DOCS_CANVAS_EXPERIMENTAL_NOTICE = """# Experimental Skill

`docs-canvas` is converted from an upstream placeholder and is not installed by default.
Install it explicitly with `--skill docs-canvas` only when you want to evaluate it.

Promotion requires verified Cursor Canvas rendering plus Claude Code and Codex fallback
evaluation for navigation, code blocks, diagrams, cross-references, and a standalone artifact.
The bundled `references/smoke-example.html` is a structural smoke fixture, not proof of a
successful live-host rendering.
"""


@dataclass(frozen=True)
class SourceSkill:
    name: str
    description: str
    explicit_only: bool
    source_file: Path
    source_root: Path
    plugin_root: Path
    plugin_name: str
    plugin_version: str
    license_id: str
    license_file: Path
    body: str
    has_agents: bool
    has_hooks: bool
    has_mcp: bool


def split_frontmatter(text: str, path: Path) -> tuple[list[str], str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"{path}: missing YAML frontmatter")
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return lines[1:index], "".join(lines[index + 1 :]).lstrip("\n")
    raise ValueError(f"{path}: unterminated YAML frontmatter")


class StrictSafeLoader(yaml.SafeLoader):
    pass


def construct_unique_mapping(
    loader: StrictSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[object, object]:
    mapping: dict[object, object] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"duplicate frontmatter field: {key}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


StrictSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, construct_unique_mapping
)


def frontmatter_fields(lines: list[str], path: Path) -> dict[str, object]:
    normalized_lines: list[str] = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if stripped.startswith("description: "):
            value = stripped.removeprefix("description: ")
            if ": " in value and not value.startswith(('"', "'", ">", "|")):
                line_ending = "\n" if line.endswith("\n") else ""
                line = f"description: {json.dumps(value, ensure_ascii=False)}{line_ending}"
        normalized_lines.append(line)
    try:
        loaded = yaml.load("".join(normalized_lines), Loader=StrictSafeLoader)
    except ValueError:
        raise
    except yaml.YAMLError as error:
        raise ValueError(f"{path}: invalid YAML frontmatter: {error}") from error
    if not isinstance(loaded, dict):
        raise ValueError(f"{path}: YAML frontmatter must be a mapping")
    if not all(isinstance(key, str) for key in loaded):
        raise ValueError(f"{path}: frontmatter fields must be strings")
    unknown = sorted(set(loaded) - SUPPORTED_FRONTMATTER_FIELDS)
    if unknown:
        raise ValueError(
            f"{path}: unsupported frontmatter field: {', '.join(unknown)}"
        )
    return loaded


def frontmatter_bool(value: object, field: str, path: Path) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool) and value in {0, 1}:
        return bool(value)
    raise ValueError(f"{path}: {field} must be a YAML boolean or 0/1")


def find_plugin_root(skill_file: Path, source: Path) -> Path:
    for parent in skill_file.parents:
        if (parent / ".cursor-plugin" / "plugin.json").is_file():
            return parent
        if parent == source:
            break
    raise ValueError(f"{skill_file}: no parent plugin manifest")


def declared_skill_files(source: Path) -> list[Path]:
    files: list[Path] = []
    for manifest_file in sorted(source.rglob(".cursor-plugin/plugin.json")):
        if manifest_file.is_symlink():
            raise ValueError(f"{manifest_file}: symlink plugin manifests are not allowed")
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        relative = manifest.get("skills")
        if not relative:
            continue
        if not isinstance(relative, str):
            raise ValueError(f"{manifest_file}: skills must be a relative path string")
        plugin_root = manifest_file.parent.parent.resolve()
        declared_root = plugin_root / relative
        if declared_root.is_symlink():
            raise ValueError(f"{manifest_file}: symlink skills directories are not allowed")
        skill_root = declared_root.resolve()
        try:
            skill_root.relative_to(plugin_root)
        except ValueError as error:
            raise ValueError(
                f"{manifest_file}: declared skills directory escapes plugin root"
            ) from error
        if not skill_root.is_dir():
            raise ValueError(f"{manifest_file}: declared skills directory does not exist")
        declared_files = sorted(skill_root.rglob("SKILL.md"))
        for skill_file in declared_files:
            if skill_file.is_symlink():
                raise ValueError(f"{skill_file}: symlink Skill files are not allowed")
        files.extend(declared_files)
    return files


def verified_license(plugin_root: Path, manifest: dict[str, object]) -> tuple[str, Path]:
    license_id = manifest.get("license")
    if license_id != "MIT":
        raise ValueError(
            f"{plugin_root}: unsupported license {license_id!r}; only verified MIT content is distributable"
        )
    license_file = plugin_root / "LICENSE"
    if not license_file.is_file() or license_file.is_symlink():
        raise ValueError(f"{plugin_root}: missing LICENSE file for declared MIT license")
    license_text = license_file.read_text(encoding="utf-8")
    required_markers = (
        "MIT License",
        "Permission is hereby granted, free of charge",
        'THE SOFTWARE IS PROVIDED "AS IS"',
    )
    if not all(marker in license_text for marker in required_markers):
        raise ValueError(f"{license_file}: incompatible with declared MIT license")
    return license_id, license_file


def normalized_name(raw_name: str, skill_file: Path) -> str:
    candidate = raw_name.strip().lower().replace("_", "-")
    candidate = re.sub(r"[^a-z0-9]+", "-", candidate).strip("-")
    folder_name = skill_file.parent.name
    if raw_name != candidate and ALLOWED_NAME.fullmatch(folder_name):
        # Existing relative links commonly use the already-valid folder name.
        candidate = folder_name
    if not candidate:
        candidate = folder_name.lower()
    if len(candidate) > 64:
        raise ValueError(f"{skill_file}: normalized name is longer than 64 characters")
    if not ALLOWED_NAME.fullmatch(candidate):
        raise ValueError(f"{skill_file}: cannot normalize skill name {raw_name!r}")
    return candidate


def normalized_description(description: str) -> str:
    # Codex reserves angle brackets in descriptions for internal parsing.
    description = description.replace("<", "").replace(">", "")
    if len(description) > 1024:
        description = description[:1020].rsplit(" ", 1)[0] + "..."
    return description


def load_skills(source: Path) -> list[SourceSkill]:
    source = source.resolve()
    candidates: list[SourceSkill] = []
    for skill_file in declared_skill_files(source):
        frontmatter, body = split_frontmatter(skill_file.read_text(encoding="utf-8"), skill_file)
        fields = frontmatter_fields(frontmatter, skill_file)
        plugin_root = find_plugin_root(skill_file, source)
        manifest = json.loads(
            (plugin_root / ".cursor-plugin" / "plugin.json").read_text(encoding="utf-8")
        )
        license_id, license_file = verified_license(plugin_root, manifest)
        raw_name = fields.get("name", skill_file.parent.name)
        if not isinstance(raw_name, str):
            raise ValueError(f"{skill_file}: name must be a string")
        name = normalized_name(raw_name, skill_file)
        guide = SERVICE_GUIDES.get((manifest["name"], name))
        if guide:
            adapter = ROOT / "scripts" / "adapters" / guide
            frontmatter, body = split_frontmatter(adapter.read_text(encoding="utf-8"), adapter)
            fields["description"] = frontmatter_fields(frontmatter, adapter)["description"]
        raw_description = fields.get("description", "")
        if not isinstance(raw_description, str):
            raise ValueError(f"{skill_file}: description must be a string")
        description = raw_description.strip()
        if not description:
            raise ValueError(f"{skill_file}: missing description")
        description = normalized_description(description)
        explicit_value = fields.get("disable-model-invocation", False)
        candidates.append(
            SourceSkill(
                name=name,
                description=description,
                explicit_only=frontmatter_bool(
                    explicit_value, "disable-model-invocation", skill_file
                ),
                source_file=skill_file,
                source_root=source,
                plugin_root=plugin_root,
                plugin_name=manifest["name"],
                plugin_version=manifest.get("version", "unknown"),
                license_id=license_id,
                license_file=license_file,
                body=body,
                has_agents="agents" in manifest,
                has_hooks="hooks" in manifest,
                has_mcp="mcpServers" in manifest,
            )
        )

    grouped: dict[str, list[SourceSkill]] = {}
    for skill in candidates:
        grouped.setdefault(skill.name, []).append(skill)

    selected: list[SourceSkill] = []
    for name, matches in grouped.items():
        if len(matches) == 1:
            selected.append(matches[0])
            continue
        preferred = PREFERRED_DUPLICATES.get(name)
        if not preferred:
            origins = ", ".join(str(item.source_file.relative_to(source)) for item in matches)
            raise ValueError(f"duplicate skill name {name!r}: {origins}")
        chosen = [item for item in matches if str(item.source_file.relative_to(source)) == preferred]
        if len(chosen) != 1:
            raise ValueError(f"preferred duplicate {preferred!r} for {name!r} was not found")
        selected.append(chosen[0])
    return sorted(selected, key=lambda item: item.name)


def yaml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def compatibility_notes(skill: SourceSkill) -> list[str]:
    notes: list[str] = []
    combined = skill.body.lower()
    if skill.name in EXPERIMENTAL_SKILLS:
        notes.append(
            "Experimental: excluded from default installation until live host evaluation passes."
        )
    if skill.has_hooks:
        notes.append("Cursor hooks are not installed; hook-driven repetition or lifecycle automation is unavailable.")
    if referenced_agent_files(skill):
        notes.append("Original agent definitions are bundled under references/cursor-agents for use as subagent prompts.")
    if skill.has_mcp:
        notes.append("This skill requires the corresponding MCP server to be configured separately.")
    if "cursor canvas" in combined or "skills-cursor/canvas" in combined:
        notes.append("When Cursor Canvas is unavailable, create a standalone HTML artifact with ordinary web technologies.")
    if "~/.cursor/projects" in combined or "agent-transcripts" in combined:
        notes.append("Cursor transcript paths are not portable; use only an equivalent transcript source exposed by the active host.")
    if "cursor sdk" in combined or "@cursor/" in combined:
        notes.append("Cursor SDK operations still require Cursor credentials and services; the host agent does not replace them.")
    return notes


def referenced_agent_files(skill: SourceSkill) -> list[Path]:
    if not skill.has_agents:
        return []
    agent_dir = skill.plugin_root / "agents"
    if not agent_dir.is_dir():
        return []
    if agent_dir.is_symlink():
        raise ValueError(f"{agent_dir}: symlink agent directories are not allowed")
    body = skill.body.lower()
    matches: list[Path] = []
    for agent_file in sorted(agent_dir.glob("*.md")):
        if agent_file.is_symlink():
            raise ValueError(f"{agent_file}: symlink agent files are not allowed")
        frontmatter, _ = split_frontmatter(
            agent_file.read_text(encoding="utf-8"), agent_file
        )
        fields = frontmatter_fields(frontmatter, agent_file)
        parsed_name = fields.get("name", "")
        if not isinstance(parsed_name, str):
            raise ValueError(f"{agent_file}: name must be a string")
        names = {agent_file.stem.lower(), parsed_name.lower()}
        if any(name and name in body for name in names):
            matches.append(agent_file)
    return matches


def adapt_hookless_workflow(skill_name: str, body: str, host: str) -> str:
    if skill_name == "ralph-loop":
        body = body.replace(
            "3. Confirm to the user that the Ralph loop is active, then begin working on the task.\n\n"
            "4. The stop hook automatically intercepts each turn end and feeds the same prompt "
            "back as a followup message. You will see it prefixed with `[Ralph loop iteration N.]`.",
            "3. Tell the user: Automatic continuation is unavailable on "
            f"{host}. The state file records a manual iteration; it does not activate a hook.\n\n"
            "4. Work on the first iteration. For each later iteration, the user must invoke the "
            "Skill again or the host must provide an independently verified continuation "
            "mechanism. On manual re-invocation, read the state, increment `iteration`, enforce "
            "`max_iterations`, and repeat the saved prompt.",
        )
        body = body.replace(
            "Confirm the loop is active (prompt, iteration limit, promise if set), then start "
            "working on the task immediately.",
            "Report that a manual iteration was initialized (prompt, iteration limit, and "
            "promise if set), state that automatic continuation is unavailable, then perform "
            "the first iteration.",
        )
    elif skill_name == "cancel-ralph":
        body = body.replace("an active Ralph loop", "saved manual Ralph state")
        body = body.replace("an active ralph loop", "saved manual Ralph state")
        body = body.replace("No active Ralph loop found.", "No saved manual Ralph state found.")
        body = body.replace(
            "Cancelled Ralph loop (was at iteration N).",
            "Removed saved manual Ralph state (was at iteration N).",
        )
        body = body.replace(
            "a message that no loop was active", "a message that no manual state was present"
        )
    elif skill_name == "ralph-loop-help":
        body = body.replace(
            "Each iteration:\n1. The agent receives the SAME prompt\n2. Works on the task, "
            "modifying files\n3. Tries to exit\n4. Stop hook intercepts and feeds the same "
            "prompt again\n5. The agent sees its previous work in the files\n6. Iteratively "
            "improves until completion",
            "In the original Cursor plugin, a stop hook repeats the prompt. On this host, "
            "each later iteration requires the user to invoke the Skill again or a separately "
            "verified host continuation mechanism. The saved state lets the agent read its "
            "previous work and continue without claiming that a hook is active.",
        )
        body = body.replace(
            "2. Agent works on the task\n3. Stop hook intercepts exit and feeds the same "
            "prompt back\n4. Agent sees its previous work and iterates\n5. Continues until "
            "promise detected or max iterations reached",
            "2. Agent performs one manual iteration\n3. A later invocation reads the "
            "saved prompt and increments the iteration\n4. The agent stops at the configured "
            "maximum or when the completion promise is genuinely satisfied",
        )
        body = body.replace(
            "The stop hook looks for this specific tag. Without it (or `--max-iterations`), "
            "Ralph runs indefinitely.",
            "On this host, the agent checks this tag during a manual iteration. No background "
            "or indefinite loop is created by the state file.",
        )
    elif skill_name == "advisor":
        body = body.replace(
            "When that file exists with `\"enabled\": true`, advisor mode is on for this project.",
            "When that file exists with `\"enabled\": true`, it records manual advisor "
            "preferences for the current conversation; it does not install lifecycle hooks.",
        )
        body = body.replace(
            "| `/advisor nudge on` / `off` | Toggle the end-of-turn reminder posted by the "
            "plugin's stop hook (default on). |",
            "| `/advisor nudge on` / `off` | Record a nudge preference only. Automatic "
            "end-of-turn nudges are unavailable on this host. |",
        )
        body = body.replace(
            "that re-binds the mode to this conversation, the hooks re-fill `conversation_id` "
            "and `transcript_path`, and the next consult starts a fresh advisor instead of "
            "resuming another chat's.",
            "that re-binds the manual preferences to this conversation. Leave "
            "`conversation_id` and `transcript_path` null unless the active host explicitly "
            "provides safe current-conversation values. The next consult starts a fresh advisor "
            "instead of resuming another chat's.",
        )
        body = body.replace(
            "The plugin's hooks fill in `conversation_id`, `transcript_path`, `consults`, and "
            "`last_consult_at`. Leave them alone.",
            "Automatic checkpoint and end-of-turn nudge hooks are unavailable. Keep "
            "`conversation_id` and `transcript_path` null unless the active host exposes them "
            "for this conversation. Update `consults` and `last_consult_at` manually only after "
            "a successful consult.",
        )
        body = body.replace(
            "Confirm in one line: `Advisor on: <slug>. I'll consult it before major decisions, "
            "when I'm stuck, and before I call the task done.` Then continue with any task in "
            "the same message.",
            "Confirm in one line: `Advisor preferences saved: <slug>. Automatic checkpoints "
            "and nudges are unavailable; I will consult only when explicitly invoked in this "
            "conversation.` Then continue with any task in the same message.",
        )
        body = body.replace(
            "Keep the advisor's full response out of the chat unless the user asks; the hooks "
            "also append it to `.cursor/advisor/log.md`.",
            "Keep the advisor's full response out of the chat unless the user asks. If a log is "
            "required, append it explicitly and report that write; no hook records it.",
        )
        body = body.replace(
            "Keep the advisor's full response out of the chat unless the user asks; the hooks "
            "also append it to",
            "Keep the advisor's full response out of the chat unless the user asks. If a log "
            "is required, append it explicitly and report that write; no hook records it at",
        )
        start = body.find("## End-of-turn nudge")
        end = body.find("## Disabling", start)
        if start != -1 and end != -1:
            body = (
                body[:start]
                + "## End-of-turn nudge\n\n"
                + "Automatic checkpoint and end-of-turn nudge hooks are unavailable on this "
                + "host. Do not promise or wait for a follow-up message. The user must invoke "
                + "`/advisor ask ...` explicitly for each consult. The `nudge` field is only a "
                + "saved preference for a future verified host integration.\n\n"
                + body[end:]
            )
    return body


def adapt_pr_review_canvas(skill_name: str, body: str) -> str:
    if skill_name != "pr-review-canvas":
        return body

    body = body.replace(
        "gh api repos/{owner}/{repo}/pulls/{number}/files --paginate \\\n"
        "  --jq '[.[] | {key: (.filename | gsub(\"[^a-zA-Z0-9]\"; \"_\")), "
        "value: (.patch // \"\")}] | from_entries' \\\n"
        "  > /tmp/pr-patches-{number}.json",
        "gh api repos/{owner}/{repo}/pulls/{number}/files --paginate \\\n"
        "  --jq '.[] | {key: .filename, value: (.patch // \"\")}' \\\n"
        "  | jq -s 'from_entries' \\\n"
        "  > /tmp/pr-patches-{number}.json",
    )
    body = body.replace(
        "The diff data keys should match the `data-diff` attribute values in the HTML:\n"
        "```html\n<div data-diff=\"path_to_file_ts\"></div>\n```",
        "The JSON key remains the exact original filename so distinct paths never collide. "
        "The `data-diff` attribute must contain that same filename with HTML attribute "
        "escaping only; the browser decodes the attribute before the renderer uses it as a "
        "JSON key. When generating placeholders in Python, use:\n"
        "```python\nimport html\n\n"
        "safe_filename = html.escape(filename, quote=True)\n"
        "placeholder = f'<div data-diff=\"{safe_filename}\"></div>'\n```",
    )
    return body


PSTACK_CONFIG_CONSUMERS = {
    "arena",
    "interrogate",
    "poteto-help",
    "poteto-mode",
    "swarm",
}

PSTACK_PLUGIN = "pstack"
PSTACK_CODEX_ADAPTER = ROOT / "scripts" / "adapters" / "pstack-codex.md"
PSTACK_CODEX_ADAPTER_REFERENCE = "references/codex-adapter.md"

PSTACK_SHAPE_PATTERN = re.compile(
    r"Shape:\n\n```\n---\n.*?\n---\n(?P<lines>.*?)\n```", re.DOTALL
)
PSTACK_SAFE_COMMENTS = (
    "# pstack model configuration. Consumers read this file explicitly.",
    "# `inherit-parent` or `auto` means: omit the subagent model parameter.",
    "# defaults: 3",
    "# budget: medium (host-controlled)",
)


def replace_required(body: str, old: str, new: str, skill_name: str) -> str:
    if old not in body:
        raise ValueError(
            f"{skill_name}: upstream text changed; update the conversion rule for: {old[:72]!r}"
        )
    return body.replace(old, new)


def safe_pstack_shape(body: str, skill_name: str) -> str:
    match = PSTACK_SHAPE_PATTERN.search(body)
    if match is None:
        raise ValueError(f"{skill_name}: upstream model-rule shape not found")
    roles = [
        line.split(":", 1)[0]
        for line in match.group("lines").splitlines()
        if line and not line.startswith("#")
    ]
    if not roles:
        raise ValueError(f"{skill_name}: upstream model-rule shape lists no roles")
    shape = "\n".join(
        [*PSTACK_SAFE_COMMENTS, *(f"{role}: inherit-parent" for role in roles)]
    )
    return body[: match.start()] + f"Shape:\n\n```\n{shape}\n```" + body[match.end() :]


def adapt_pstack_config(skill_name: str, body: str, models_file: str) -> str:
    body = body.replace("pstack-models.mdc", models_file)
    if skill_name in PSTACK_CONFIG_CONSUMERS:
        body = (
            f"> Model configuration: Read `{models_file}` before choosing any model. The host "
            "does not load this file automatically. Use only the role lines in that file and "
            "only exact model identifiers accepted by the current host. For `auto` or "
            "`inherit-parent`, omit the subagent model parameter.\n\n"
            + body
        )
    if skill_name == "poteto-help":
        body = body.replace("model rule is missing", "model configuration file is missing")
        body = replace_required(
            body,
            "writes a rule. The rule applies to new chats.",
            f"writes `{models_file}`. Each Skill that uses it reads it when invoked.",
            skill_name,
        )
        return replace_required(
            body,
            "The rule from `/setup-pstack` applies to new chats. Start one.",
            f"Check the role in `{models_file}` and rerun the Skill that uses it.",
            skill_name,
        )
    if skill_name != "setup-pstack":
        return body

    def swap(old: str, new: str) -> None:
        nonlocal body
        body = replace_required(body, old, new, skill_name)

    swap(
        f"Write `{models_file}`, an always-applied rule that sets pstack's model per role.",
        f"Write `{models_file}`, a shared configuration file that each converted pstack Skill "
        "reads explicitly. It is not loaded automatically by the host.",
    )
    swap(
        "Enumerate the model slugs you can pass to a `Task` subagent in this session. That is "
        "the dependable source. If Cursor also exposes a models API or CLI that lists the "
        "user's entitled models, prefer it for completeness. If you cannot detect any, ask "
        "the user to paste the slugs they have access to. Never write a real slug you have "
        "not confirmed is available. The aliases `inherit-parent` and `auto` are always valid "
        "even though they are not detected slugs.",
        "Use the current host's subagent interface or its validation error to obtain model "
        "identifiers it actually accepts in this session. Do not use a Cursor model API for "
        "Claude Code or Codex. If the host cannot enumerate models without running a paid "
        "call, ask the user to select from identifiers already accepted in this session, or "
        "use `inherit-parent`. Never write an unverified real identifier. The aliases "
        "`inherit-parent` and `auto` mean to omit the subagent model parameter.",
    )
    load_heading = "### 2. Load current state\n\n"
    budget_heading = "### 3. Budget, map, and confirm"
    load_start = body.index(load_heading) + len(load_heading)
    budget_heading_start = body.index(budget_heading, load_start)
    body = (
        body[:load_start]
        + f"If `{models_file}` exists, read its budget and role values. Keep choices for roles "
        "listed in step 5, including `inherit-parent` and `auto`. Flag any model identifier "
        "that the current host does not accept for review in step 3. Drop retired roles and "
        "report them. Use the step 5 defaults for new or unset roles.\n\n"
        + body[budget_heading_start:]
    )
    budget_start = body.find("**(b) Apply it.**")
    budget_end = body.find("**(c) Show the roles and confirm.**")
    if budget_start == -1 or budget_end == -1 or budget_end < budget_start:
        raise ValueError(f"{skill_name}: upstream budget step not found")
    body = (
        body[:budget_start]
        + "**(b) Apply it.** Treat the budget as a selection preference, not as syntax inside a "
        "model name. Choose only exact identifiers accepted by the current host. If the host "
        "exposes reasoning effort separately, set it through that interface. If it exposes "
        "distinct model identifiers for effort tiers, choose only an identifier present in "
        "the accepted set. Do not construct a model identifier by editing a suffix. When no "
        "accepted identifier satisfies the requested budget, mark the role as needing a "
        "choice or use `inherit-parent` after confirmation.\n\n"
        + body[budget_end:]
    )
    swap(
        f"Write `{models_file}` with `alwaysApply: true`, the `# defaults: 3` line, a `# budget` "
        "line with the chosen label and the effort that label names, and one line per role, "
        "using the same labels poteto-mode "
        "uses. Overwrite the whole file so re-runs stay idempotent. Shape:",
        f"Write `{models_file}` as plain Markdown with the `# defaults: 3` and `# budget` "
        "comments and one line per role. Converted pstack consumers read this file explicitly. "
        "Overwrite the whole file so re-runs stay idempotent. Use only exact "
        "identifiers accepted by the current host. Shape:",
    )
    body = safe_pstack_shape(body, skill_name)
    swap(
        "Tell the user the rule was written and that it applies to new sessions. Re-running "
        "this skill updates it.",
        "Tell the user the shared file was written. Explain that it is not loaded "
        "automatically by the host: each converted pstack Skill reads it when invoked. Do not "
        "claim a configured model is active until a consuming Skill successfully launches a "
        "subagent with that exact identifier. Re-running this Skill updates the file.",
    )
    return body


def adapt_docs_canvas(skill_name: str, body: str, host: str) -> str:
    if skill_name != "docs-canvas":
        return body

    if host == "Claude Code":
        fallback_example = (
            "### Claude Code fallback example\n\n"
            "Write one self-contained `docs-canvas.html` file in the requested project "
            "directory, then report its absolute path. Embed CSS, JavaScript, diagrams, and "
            "source citations in that file; do not claim that Cursor Canvas rendered it."
        )
    else:
        fallback_example = (
            "### Codex fallback example\n\n"
            "Write one self-contained `docs-canvas.html` file in the workspace and return a "
            "clickable local file link. Embed CSS, JavaScript, diagrams, and source citations "
            "in that file; do not claim that Cursor Canvas rendered it."
        )

    evaluation = f"""

## Experimental host contract

This converted Skill is experimental because its upstream workflow is still a placeholder.
It is excluded from default installation. Use it only when the user explicitly selects it,
and describe the result as an evaluation artifact rather than a production-ready canvas.

### Cursor Canvas example

Only when the active host actually exposes Cursor Canvas, read the installed Canvas SDK Skill
and type declarations, build the documented section/card components, and verify the rendered
canvas. Do not infer SDK availability from this text.

{fallback_example}

### Required smoke evaluation

Before reporting success, verify the produced artifact has all of the following:

1. navigation links whose fragment targets exist;
2. syntax-readable code blocks;
3. at least one diagram with an accessible label or text alternative;
4. cross-references that resolve to sections or cited source paths; and
5. one standalone output that does not require local package trees or external assets.

Use `references/smoke-example.html` as a structural baseline. Passing that static fixture is
not evidence that {host} or Cursor Canvas rendered a newly generated artifact; report live
rendering as unverified unless it was actually exercised.
"""
    return body.rstrip() + evaluation


def uses_pstack_codex_adapter(skill: SourceSkill, target: str) -> bool:
    return target == "codex" and skill.plugin_name == PSTACK_PLUGIN


def adapt_codex_pstack_models(skill_name: str, body: str) -> str:
    def replace_line(prefix: str, instruction: str) -> str:
        pattern = rf"^{re.escape(prefix)}[^\n]*"
        rewritten, count = re.subn(pattern, lambda _: instruction, body, flags=re.MULTILINE)
        if count != 1:
            raise ValueError(f"{skill_name}: expected one upstream line starting with {prefix!r}")
        return rewritten

    if skill_name == "poteto-mode":
        start = body.index("**Defaults for every `Task` call.**")
        stop = body.index("You own every subagent's work.", start)
        return body[:start] + (
            "Use file pointers in worker briefs. Resolve the model when dispatching each role, "
            "following the Codex adapter. A missing file, missing role, `auto`, or "
            "`inherit-parent` silently inherits the session model.\n\n"
            "Use `feature, refactoring`, `bug-fix`, `perf-issue`, or `hillclimb` for the "
            "matching code playbook. Use `judgment and prose` for prose and judgment, and "
            "`swarm workers` for mechanical edits and verification. Routed skills choose their "
            "own roles.\n\n"
        ) + body[stop:]
    if skill_name == "swarm":
        return replace_line(
            "3. Pick the worker model from",
            "3. Use the `swarm workers` line in `~/.codex/pstack-models.md` and apply the Codex "
            "adapter's model rules when dispatching each worker. For a model race, name each arm's "
            "explicit model up front. For inheritance omit `model`.",
        )
    if skill_name == "arena":
        body = replace_line(
            "3. Pick the runners from",
            "3. Use the `arena runners` line in `~/.codex/pstack-models.md`. A configured list has "
            "one seat per entry. If the role is unset or its value is a standalone `auto` or "
            "`inherit-parent`, use the parent model for three independent candidates. "
            "Apply the Codex adapter's model rules per seat when dispatching. Distinguish "
            "independent candidates on the same model from candidates on different models.",
        )
        return replace_line(
            "After all Phase B candidates complete, spawn one readonly judge from",
            "After all Phase B candidates complete, use the `arena cross-judge pool` line in "
            "`~/.codex/pstack-models.md`. Spawn one readonly judge using the first explicitly "
            "configured, supported model from a known different vendor than the parent's. "
            "If a model is rejected, report the rejected override and try the next eligible "
            "entry. If no eligible model works, report that the cross-judge was unavailable "
            "and proceed to Phase D. When the judge runs, it scores each candidate by path "
            "label on each rubric criterion and recommends a base.",
        )
    if skill_name == "setup-pstack":
        return replace_required(
            body,
            "For panel roles (arena runners, interrogate reviewers) the value is a list, and one "
            "subagent runs per entry, alias entries included, so the list length sets the count.",
            "For panel roles (arena runners, interrogate reviewers), a standalone `auto` or "
            "`inherit-parent` keeps the default panel size and uses the parent model for every seat. "
            "A configured list sets the seat count, including entries that inherit.",
            skill_name,
        )
    if skill_name == "poteto-help":
        body = replace_required(
            body, "every role uses its default model", "worker roles inherit the session model", skill_name
        )
        return replace_required(
            body, "every role keeps its default model", "worker roles inherit the session model", skill_name
        )
    return body


def adapt_morpho_transactions(body: str) -> str:
    upstream_signature_step = (
        "If `data.status` is `signature_required`, the user signs each "
        "`data.signatures[].typed_data` message in their own wallet and gives you the "
        "signatures; call the same tool again with `continuation` and those signatures."
    )
    if body.count(upstream_signature_step) != 1:
        raise ValueError("Morpho safe-transactions: upstream signature step changed; review the wallet boundary")
    body = body.replace(
        upstream_signature_step,
        "If `data.status` is `signature_required`, stop and explain that approval must happen in "
        "the user's wallet. Do not collect signatures or continue the transaction in the agent.",
    )
    return (
        "If the external Morpho MCP or any required tool is unavailable, stop before preparing "
        "anything. The user reviews, signs and submits in their own wallet. "
        "If the request supplies wallet signatures or signed payloads, stop before any tool call. "
        "Do not echo or forward the signatures or payloads.\n\n" + body
    )


def adapt_body(skill: SourceSkill, target: str) -> str:
    if target == "claude-code":
        user_skills = "~/.claude/skills/"
        project_skills = ".claude/skills/"
        state_root = ".claude/"
        models_file = "~/.claude/pstack-models.md"
        host = "Claude Code"
    else:
        user_skills = "~/.codex/skills/"
        project_skills = ".agents/skills/"
        state_root = ".codex/"
        models_file = "~/.codex/pstack-models.md"
        host = "Codex"

    body = skill.body
    protected = "__CURSOR_CANVAS_SKILLS_PATH__"
    body = body.replace("~/.cursor/skills-cursor/", protected)
    body = body.replace("~/.cursor/skills/", user_skills)
    body = body.replace(".cursor/skills/", project_skills)
    body = body.replace(protected, "~/.cursor/skills-cursor/")
    body = body.replace("~/.cursor/rules/pstack-models.mdc", models_file)
    body = body.replace(".cursor/advisor/", f"{state_root}advisor/")
    body = body.replace(".cursor/ralph/", f"{state_root}ralph/")
    body = body.replace(".cursor/ralph", f"{state_root}ralph")
    canvas_instruction = (
        "Read `~/.cursor/skills-cursor/canvas/SKILL.md` first. It contains the generation "
        "policy, design guidance, slop rules, self-check, and file-path conventions you must "
        "follow. The full component and hook surface is declared in "
        "`~/.cursor/skills-cursor/canvas/sdk/index.d.ts` and its sibling `.d.ts` files — read "
        "them to discover exact exports and prop shapes rather than guessing."
    )
    canvas_fallback = (
        "If the Cursor Canvas SDK is available, read its `SKILL.md` and type declarations "
        "before using it. Otherwise, skip Cursor SDK calls and produce an equivalent "
        "standalone HTML artifact with ordinary HTML, CSS, and JavaScript."
    )
    body = body.replace(canvas_instruction, canvas_fallback)
    cursor_transcript_location = (
        "Transcripts live at `~/.cursor/projects/<slug>/agent-transcripts/<uuid>/<uuid>.jsonl`, "
        "where `<slug>` is the workspace path with the leading slash dropped and each \"/\" "
        "turned into \"-\" (so `/Users/you/proj` becomes `Users-you-proj`). Every line is one "
        "chat message."
    )
    portable_transcript_location = (
        "Use only the active host's transcript source when it is explicitly exposed for the "
        "current workspace. Do not scan unrelated project or user-session directories. If the "
        "host does not expose transcripts, say so and continue with live repository state and "
        "the current conversation."
    )
    body = body.replace(cursor_transcript_location, portable_transcript_location)
    if skill.plugin_name == PSTACK_PLUGIN and skill.name == "reflect":
        body = replace_required(
            body,
            "Read the whole transcript.",
            "Read only the current session's transcript when the host exposes it. "
            "If it is unavailable, use the current conversation.",
            skill.name,
        )
    body = body.replace(
        "The parent finds its own transcript file before fanning out. The system prompt names "
        "the active workspace's `agent-transcripts/` directory. Use that path. Do not glob "
        "across `~/.cursor/projects/*/`. That crosses workspace boundaries and reads private "
        "chats from unrelated projects.",
        "Before fanning out, use the current transcript only when the active host explicitly "
        "exposes it. Do not scan other project or user-session roots. If no current transcript "
        "is exposed, continue from the current conversation and live workspace state.",
    )
    body = body.replace(
        "Locate the active workspace's transcripts before fanning out. The system prompt names "
        "the workspace's `agent-transcripts/` directory. Use only that path. Don't glob across "
        "`~/.cursor/projects/*/`. That crosses workspace boundaries and reads private chats "
        "from unrelated projects.",
        "Before fanning out, use workspace transcripts only when the active host explicitly "
        "exposes them. Do not scan other project or user-session roots. If transcripts are not "
        "available, continue from the current conversation and live workspace state.",
    )
    body = body.replace(
        "Read this run's transcript under the active workspace's `agent-transcripts/` directory "
        "(the system prompt names the path). Don't glob across `~/.cursor/projects/*/`. That "
        "reads unrelated private chats.",
        "Read this run's transcript only when the active host explicitly exposes it. Do not "
        "scan other project or user-session roots. If it is unavailable, audit the run from "
        "the current conversation and decision log.",
    )
    body = body.replace(
        "Before fanning out, find this conversation's transcript in the `agent-transcripts/` "
        "directory the system prompt names. Do not glob across `~/.cursor/projects/*/`. That "
        "crosses workspace boundaries and reads private chats from unrelated projects.",
        "Before fanning out, use the current transcript only when the active host explicitly "
        "exposes it. Do not scan other project or user-session roots. If no current transcript "
        "is exposed, continue from the current conversation and live workspace state.",
    )
    body = adapt_hookless_workflow(skill.name, body, host)
    body = adapt_pr_review_canvas(skill.name, body)
    body = adapt_pstack_config(skill.name, body, models_file)
    if uses_pstack_codex_adapter(skill, target):
        body = adapt_codex_pstack_models(skill.name, body)
    body = adapt_docs_canvas(skill.name, body, host)
    if (skill.plugin_name, skill.name) == ("morpho", "safe-transactions"):
        body = adapt_morpho_transactions(body)

    notes = compatibility_notes(skill)
    preface = [
        f"> {host} compatibility: converted from Cursor plugin `{skill.plugin_name}` v{skill.plugin_version}.",
        "> Use the host's equivalent tool or subagent interface when the text names a Cursor-specific control.",
        "> Never claim that an unavailable hook, MCP server, named agent, or Cursor service ran.",
    ]
    if uses_pstack_codex_adapter(skill, target):
        preface.append(
            f"> Read `{PSTACK_CODEX_ADAPTER_REFERENCE}` in this Skill folder once per session. It "
            "maps Cursor tools, subagent fields, models, paths, and Cursor-only features to Codex."
        )
    preface.extend(f"> {note}" for note in notes)
    return "\n".join(preface) + "\n\n" + body.rstrip() + "\n"


TEXT_RESOURCE_SUFFIXES = {
    ".css",
    ".html",
    ".js",
    ".json",
    ".md",
    ".mjs",
    ".py",
    ".sh",
    ".toml",
    ".ts",
    ".txt",
    ".yaml",
    ".yml",
}

FORBIDDEN_SUPPORT_DIRECTORIES = {
    ".cache",
    ".git",
    ".hg",
    ".mypy_cache",
    ".pytest_cache",
    ".svn",
    "__pycache__",
    "node_modules",
    "vendor",
}
FORBIDDEN_SECRET_SUFFIXES = {".key", ".p12", ".pem", ".pfx"}
FORBIDDEN_SECRET_NAMES = {
    "credentials.json",
    "id_ed25519",
    "id_rsa",
    "secrets.json",
}


def validate_support_tree(skill: SourceSkill) -> None:
    support_root = skill.source_file.parent
    for path in support_root.rglob("*"):
        relative = path.relative_to(support_root)
        if path.is_symlink():
            raise ValueError(f"{path}: symlink support paths are not allowed")
        if any(part in FORBIDDEN_SUPPORT_DIRECTORIES for part in relative.parts):
            raise ValueError(f"{path}: forbidden support path")
        name = path.name.lower()
        if (
            name == ".env"
            or name.startswith(".env.")
            or name in FORBIDDEN_SECRET_NAMES
        ):
            raise ValueError(f"{path}: forbidden support path")
        if path.is_file() and path.suffix.lower() in FORBIDDEN_SECRET_SUFFIXES:
            raise ValueError(f"{path}: forbidden support path")


def adapt_support_text(text: str, target: str) -> str:
    if target == "claude-code":
        user_skills = "~/.claude/skills/"
        project_skills = ".claude/skills/"
        state_root = ".claude/"
    else:
        user_skills = "~/.codex/skills/"
        project_skills = ".agents/skills/"
        state_root = ".codex/"

    protected = "__CURSOR_CANVAS_SKILLS_PATH__"
    text = text.replace("~/.cursor/skills-cursor/", protected)
    text = text.replace("~/.cursor/skills/", user_skills)
    text = text.replace(".cursor/skills/", project_skills)
    text = text.replace(protected, "~/.cursor/skills-cursor/")
    text = text.replace(
        f"(workspace `{project_skills}`, user-level `{user_skills}`, or "
        "plugin-installed paths under `~/.cursor/plugins/`)",
        f"(workspace `{project_skills}`, user-level `{user_skills}`, or another "
        "host-installed Skill root explicitly exposed in the active session)",
    )
    text = text.replace(
        "search `~/.cursor/plugins/` for a file whose path ends in `skills/poteto-mode/SKILL.md`. "
        "If more than one file matches, use the copy whose `.cursor-plugin/plugin.json` has the "
        "highest `version`.",
        f"look for `{project_skills}poteto-mode/SKILL.md` in the workspace, then "
        f"`{user_skills}poteto-mode/SKILL.md`. Use the first that exists.",
    )
    text = text.replace(
        f"(under `{project_skills}`, `{user_skills}`, or `~/.cursor/plugins/`)",
        f"(under `{project_skills}` or `{user_skills}`)",
    )
    text = text.replace(
        "Inspect only transcript files under "
        "`~/.cursor/projects/<workspace-slug>/agent-transcripts/` that are new or have newer "
        "mtimes than the index.",
        "Inspect transcript files only when the active host explicitly exposes a transcript "
        "source for the current workspace. Process only entries newer than the index. If no "
        "source is exposed, do not scan user or unrelated project directories; report that "
        "transcript mining is unavailable.",
    )
    text = text.replace(
        ".cursor/hooks/state/continual-learning-index.json",
        f"{state_root}continual-learning/index.json",
    )
    text = text.replace(
        "A local transcript under the active workspace's `agent-transcripts/` directory "
        "(the system prompt names the path. Do not glob across "
        "`~/.cursor/projects/*/`, that crosses workspace boundaries and reads private chats "
        "from unrelated projects), a cloud-agent URL, or a pushed branch.",
        "A local transcript only when the active host explicitly exposes it for the current "
        "workspace, a cloud-agent URL, or a pushed branch. Never scan other project or user "
        "session roots for transcripts.",
    )
    text = text.replace(
        "Read each candidate's local transcript under the active workspace's "
        "`agent-transcripts/` directory (the system prompt names this path). Do not glob "
        "across `~/.cursor/projects/*/`. That crosses workspace boundaries and reads private "
        "chats from unrelated projects.",
        "Read each candidate transcript only when the active host explicitly exposes it for "
        "the current workspace. Never scan other project or user session roots. If no "
        "transcript is exposed, grade from the produced artifacts and state that chain-level "
        "verification was unavailable.",
    )
    text = text.replace(
        "# Transcripts dir: ~/.cursor/projects/<slugified-repo-path>/agent-transcripts.\n"
        "slug=$(printf '%s' \"$main_wt\" | sed 's#^/##; s#/#-#g')\n"
        'transcripts="$HOME/.cursor/projects/$slug/agent-transcripts"',
        "# Optional, explicitly supplied transcript root for the active workspace only.\n"
        "# Leave unset when the host does not expose workspace transcripts.\n"
        'transcripts="${POTETO_TRANSCRIPTS_DIR:-}"',
    )
    return text


def adapt_copied_resources(destination: Path, target: str) -> None:
    for path in destination.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in TEXT_RESOURCE_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        adapted = adapt_support_text(text, target)
        if adapted != text:
            path.write_text(adapted, encoding="utf-8")


def adapt_codex_poteto_resources(destination: Path) -> None:
    agent = destination / "references" / "cursor-agents" / "poteto-agent.md"
    if agent.is_file():
        text = agent.read_text(encoding="utf-8")
        text = replace_required(text, "model: claude-opus-5-5-xhigh-fast\n", "", agent.name)
        text = replace_required(
            text,
            "Read the `poteto-mode` skill's `SKILL.md` in full before doing any work, including its "
            "inline Principles index. Use the absolute path your parent gave you.",
            "Locate the `poteto-mode` skill's `SKILL.md` using the absolute path your parent gave you.",
            agent.name,
        )
        text = replace_required(
            text,
            "If no such file exists, stop and tell your parent.",
            "If no such file exists, stop and tell your parent. Before doing any work, read that "
            "`SKILL.md` in full and read `principles.md` beside that file.",
            agent.name,
        )
        text = replace_required(
            text, "including its inline Principles index", "and its linked `principles.md`", agent.name
        )
        text = replace_required(
            text, " Substituting `generalPurpose` skips that read and drifts.", "", agent.name
        )
        agent.write_text(text, encoding="utf-8")

    for name, role in (
        ("feature", "feature, refactoring"),
        ("refactoring", "feature, refactoring"),
        ("bug-fix", "bug-fix"),
        ("perf-issue", "perf-issue"),
        ("hillclimb", "hillclimb"),
    ):
        path = destination / "playbooks" / f"{name}.md"
        if path.is_file():
            old = f"your configured {name} model (default `claude-opus-5-5-xhigh-fast`)"
            text = replace_required(path.read_text(encoding="utf-8"), old, f"the `{role}` role", path.name)
            path.write_text(text, encoding="utf-8")

    evaluation = destination / "playbooks" / "eval.md"
    if evaluation.is_file():
        text = replace_required(
            evaluation.read_text(encoding="utf-8"),
            "on different models per the **arena** skill's Phase B",
            "per the **arena** skill's Phase B, using different models when configured and supported",
            evaluation.name,
        )
        text = replace_required(
            text, "runs on `claude-opus-5-5-medium-fast`", "inherits the session model", evaluation.name
        )
        text = replace_required(
            text,
            "(skip the judge when deterministic checks decide the outcome)",
            "(skip the judge when deterministic checks decide the outcome or Phase C finds no "
            "eligible model). Report the judge's absence when the rubric required one",
            evaluation.name,
        )
        evaluation.write_text(text, encoding="utf-8")


def copy_support_files(skill: SourceSkill, destination: Path, target: str) -> None:
    validate_support_tree(skill)
    for child in skill.source_file.parent.iterdir():
        if child.name == "SKILL.md":
            continue
        target_path = destination / child.name
        if child.is_dir():
            shutil.copytree(child, target_path)
        else:
            shutil.copy2(child, target_path)

    for agent_file in referenced_agent_files(skill):
        agent_destination = destination / "references" / "cursor-agents"
        agent_destination.mkdir(parents=True, exist_ok=True)
        shutil.copy2(agent_file, agent_destination / agent_file.name)

    shutil.copy2(skill.license_file, destination / "LICENSE")
    adapt_copied_resources(destination, target)
    worker = destination / "worker.md"
    if skill.plugin_name == PSTACK_PLUGIN and skill.name == "poteto-mode" and worker.is_file():
        instructions = worker.read_text(encoding="utf-8")
        worker.write_text(
            "Apply these instructions within the active host's permissions and the operator's "
            "authorized scope. Follow host confirmation requirements and open a PR only when "
            "authorized.\n\n" + instructions,
            encoding="utf-8",
        )
    if uses_pstack_codex_adapter(skill, target):
        if skill.name in {"poteto-mode", "poteto-help"}:
            adapt_codex_poteto_resources(destination)
        adapter = destination / PSTACK_CODEX_ADAPTER_REFERENCE
        adapter.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PSTACK_CODEX_ADAPTER, adapter)


MARKDOWN_RELATIVE_LINK = re.compile(r"\]\((\.{1,2}/[^)\s#]+)(#[^)\s]*)?\)")


def externalize_links(skill: SourceSkill, destination: Path, revision: str | None) -> None:
    """Point relative links that leave the Skill at the pinned upstream file.

    Only the Skill folder is installed, so a link to plugin-level docs would
    dangle. Links to the Skill's own files and to sibling Skills stay relative.
    """
    skill_source = skill.source_file.parent.resolve()
    source_root = skill.source_root.resolve()
    for file in sorted(destination.rglob("*.md")):
        counterpart = skill_source / file.relative_to(destination)
        if not counterpart.is_file():
            continue
        text = file.read_text(encoding="utf-8")

        def pin(match: re.Match[str]) -> str:
            link, fragment = match.group(1), match.group(2) or ""
            target = (counterpart.parent / link).resolve()
            if target.is_relative_to(skill_source) or target.is_relative_to(skill_source.parent):
                return match.group(0)
            if not target.exists() or not target.is_relative_to(source_root):
                raise ValueError(f"{counterpart}: link target does not exist upstream: {link}")
            if revision is None:
                raise ValueError(
                    f"{counterpart}: cannot pin link {link}: the source has no git revision"
                )
            kind = "tree" if target.is_dir() else "blob"
            relative = target.relative_to(source_root).as_posix()
            return f"]({UPSTREAM_REPOSITORY}/{kind}/{revision}/{relative}{fragment})"

        pinned = MARKDOWN_RELATIVE_LINK.sub(pin, text)
        if pinned != text:
            file.write_text(pinned, encoding="utf-8")


def short_description(description: str) -> str:
    plain = re.sub(r"[`*_#]", "", description).strip()
    if len(plain) > 64:
        plain = plain[:61].rsplit(" ", 1)[0] + "..."
    if len(plain) < 25:
        plain = f"Use this workflow: {plain}"
    return plain[:64]


def write_codex_poteto_entrypoint(destination: Path) -> None:
    path = destination / "SKILL.md"
    text = path.read_text(encoding="utf-8")
    start = text.index("\n## Principles\n")
    stop = text.index("\n## Autonomy\n", start)
    launcher = replace_required(
        text[:start] + text[stop:],
        "The Principles section below grounds every trigger.",
        "Read [Principles](./principles.md) before choosing or applying any principle.",
        "poteto-mode",
    )
    if len(launcher.encode("utf-8")) > 8_000:
        raise ValueError("poteto-mode: Codex SKILL.md exceeds the 8,000-byte main prompt limit")
    with (destination / "principles.md").open("x", encoding="utf-8") as reference:
        reference.write(text[start:stop].strip() + "\n")
    path.write_text(launcher, encoding="utf-8")


def write_skill(
    skill: SourceSkill, target: str, destination: Path, revision: str | None = None
) -> None:
    destination.mkdir(parents=True)
    copy_support_files(skill, destination, target)
    description = skill.description
    if skill.name in EXPERIMENTAL_SKILLS:
        description = f"[Experimental] {description}"
        (destination / "EXPERIMENTAL.md").write_text(
            DOCS_CANVAS_EXPERIMENTAL_NOTICE, encoding="utf-8"
        )
        references = destination / "references"
        references.mkdir(exist_ok=True)
        (references / "smoke-example.html").write_text(
            DOCS_CANVAS_SMOKE_HTML, encoding="utf-8"
        )
    if skill.name == "setup-pstack":
        description = description.replace(
            "writes an always-applied rule that overrides the skill defaults",
            "writes a shared file that converted pstack Skills read explicitly",
        )
    frontmatter = [
        "---",
        f"name: {skill.name}",
        f"description: {yaml_string(description)}",
    ]
    if target == "codex":
        frontmatter.append(f"license: {skill.license_id}")
    if target == "claude-code" and skill.explicit_only:
        frontmatter.append("disable-model-invocation: true")
    frontmatter.append("---")
    contents = "\n".join(frontmatter) + "\n\n" + adapt_body(skill, target)
    (destination / "SKILL.md").write_text(contents, encoding="utf-8")
    externalize_links(skill, destination, revision)
    if uses_pstack_codex_adapter(skill, target) and skill.name == "poteto-mode":
        write_codex_poteto_entrypoint(destination)

    if target == "codex":
        agent_dir = destination / "agents"
        agent_dir.mkdir(exist_ok=True)
        lines = [
            "interface:",
            f"  display_name: {yaml_string(skill.name.replace('-', ' ').title())}",
            f"  short_description: {yaml_string(short_description(description))}",
        ]
        if skill.explicit_only:
            lines.extend(["policy:", "  allow_implicit_invocation: false"])
        (agent_dir / "openai.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def source_revision(source: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(source), "rev-parse", "--show-toplevel", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    root, revision = result.stdout.rstrip("\n").rsplit("\n", 1)
    return revision if Path(root).resolve() == source.resolve() else None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def generated_file_hashes(output: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(output.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"generated output contains a symlink: {path}")
        if not path.is_file() or path in {
            output / "manifest.json",
            output / "manifest.sha256",
        }:
            continue
        hashes[path.relative_to(output).as_posix()] = sha256_file(path)
    return hashes


def executable_files(output: Path, paths: dict[str, str]) -> list[str]:
    return sorted(path for path in paths if (output / path).stat().st_mode & S_IXUSR)


def read_generated_manifest(output: Path) -> dict[str, object]:
    manifest_file = output / "manifest.json"
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"unrecognized generated output: {output}") from error
    if not isinstance(manifest, dict) or manifest.get("source") != UPSTREAM_REPOSITORY:
        raise ValueError(f"unrecognized generated output: {output}")
    return manifest


def verify_generated_output(output: Path) -> None:
    manifest = read_generated_manifest(output)
    checksum_file = output / "manifest.sha256"
    try:
        recorded_manifest_hash = checksum_file.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise ValueError(f"{output}: missing manifest checksum") from error
    if recorded_manifest_hash != sha256_file(output / "manifest.json"):
        raise ValueError(f"{output}: manifest checksum mismatch")
    expected_hashes = manifest.get("files")
    if not isinstance(expected_hashes, dict) or not all(
        isinstance(path, str) and isinstance(digest, str)
        for path, digest in expected_hashes.items()
    ):
        raise ValueError(f"{output}: manifest is missing generated file checksums")
    actual_hashes = generated_file_hashes(output)
    if actual_hashes != expected_hashes:
        missing = sorted(set(expected_hashes) - set(actual_hashes))
        added = sorted(set(actual_hashes) - set(expected_hashes))
        changed = sorted(
            path
            for path in set(expected_hashes) & set(actual_hashes)
            if expected_hashes[path] != actual_hashes[path]
        )
        details = f"missing={missing}, added={added}, changed={changed}"
        raise ValueError(f"{output}: generated file checksum mismatch ({details})")

    if manifest.get("schema_version", 0) >= 4:
        expected = manifest.get("executable_files")
        if not isinstance(expected, list) or not all(isinstance(path, str) for path in expected):
            raise ValueError(f"{output}: manifest is missing executable files")
        actual = executable_files(output, actual_hashes)
        if expected != actual:
            changed = sorted(set(expected) ^ set(actual))
            raise ValueError(f"{output}: generated executable files mismatch (changed={changed})")

    entries = manifest.get("skills")
    if not isinstance(entries, list) or manifest.get("skill_count") != len(entries):
        raise ValueError(f"{output}: invalid skill inventory")
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise ValueError(f"{output}: invalid skill manifest entry")
        name = entry["name"]
        if entry.get("license") != "MIT":
            raise ValueError(f"{output}: unverified license for {name}")
        claude_root = output / "claude-code" / "skills" / name
        codex_root = output / "codex" / name
        required = (
            claude_root / "SKILL.md",
            claude_root / "LICENSE",
            codex_root / "SKILL.md",
            codex_root / "LICENSE",
            codex_root / "agents" / "openai.yaml",
        )
        if not all(path.is_file() for path in required):
            raise ValueError(f"{output}: incomplete generated files for {name}")
    if manifest.get("schema_version", 0) >= 3:
        codex_plugins.verify_plugins(output, manifest.get("codex_plugins"))


def assert_safe_output(output: Path, source: Path, force: bool) -> None:
    protected = {Path("/"), Path.home().resolve(), ROOT.resolve(), ROOT.parent.resolve()}
    if output in protected:
        raise ValueError(f"refusing unsafe output directory: {output}")
    if output == source or output in source.parents or source in output.parents:
        raise ValueError("output and source directories must not contain one another")
    if not output.exists():
        return
    try:
        read_generated_manifest(output)
    except ValueError:
        raise ValueError(f"refusing to replace unrecognized output directory: {output}")
    if force:
        return
    try:
        verify_generated_output(output)
    except ValueError as error:
        raise ValueError(
            f"refusing to replace locally modified generated output: {error}; use --force"
        ) from error


def activate_generated_output(
    temporary: Path, output: Path, catalog: tuple[Path, Path] | None = None
) -> None:
    backup: Path | None = None
    try:
        if output.exists():
            backup = output.parent / f".{output.name}.backup.{uuid.uuid4().hex}"
            output.rename(backup)
        temporary.rename(output)
        if catalog is not None:
            staged, destination = catalog
            # The old catalog stays live until this final atomic replacement.
            staged.replace(destination)
    except BaseException:
        # A signal can arrive after replace commits, before Python returns.
        # The consumed staging path marks the pair as published.
        if catalog is not None and not catalog[0].exists():
            if backup is not None:
                shutil.rmtree(backup)
            raise
        if not temporary.exists() and output.exists():
            output.rename(temporary)
        if backup is not None and backup.exists() and not output.exists():
            backup.rename(output)
        raise
    if backup is not None:
        shutil.rmtree(backup)


def build(
    source: Path,
    output: Path,
    force: bool = False,
    marketplace_output: Path | None = None,
    *,
    include_personal: bool = False,
    include_noodle: bool = False,
) -> None:
    source = source.resolve()
    if output.is_symlink():
        raise ValueError(f"refusing symlink output directory: {output}")
    output = output.resolve()
    if not source.is_dir():
        raise ValueError(f"source directory does not exist: {source}")
    if marketplace_output is not None:
        if marketplace_output.is_symlink():
            raise ValueError(f"refusing symlink marketplace: {marketplace_output}")
        marketplace_output = marketplace_output.resolve()
        if marketplace_output.is_relative_to(output) or output.is_relative_to(marketplace_output):
            raise ValueError("marketplace and output paths must not overlap")
    assert_safe_output(output, source, force)
    output.parent.mkdir(parents=True, exist_ok=True)
    skills = load_skills(source)
    revision = source_revision(source)
    temporary = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=output.parent))
    try:
        manifest_skills: list[dict[str, object]] = []
        for skill in skills:
            for target in ("claude-code", "codex"):
                destination_root = temporary / target
                if target == "claude-code":
                    destination_root /= "skills"
                write_skill(skill, target, destination_root / skill.name, revision)
            manifest_skills.append(
                {
                    "name": skill.name,
                    "plugin": skill.plugin_name,
                    "plugin_version": skill.plugin_version,
                    "source": str(skill.source_file.relative_to(source)),
                    "license": skill.license_id,
                    "explicit_only": skill.explicit_only,
                    "experimental": skill.name in EXPERIMENTAL_SKILLS,
                    "default_install": skill.name not in EXPERIMENTAL_SKILLS,
                    "compatibility_notes": compatibility_notes(skill),
                }
            )

        plugin_plans = codex_plugins.plan_plugins(skills, EXPERIMENTAL_SKILLS)
        service_descriptions = {
            skill.plugin_name: skill.description
            for skill in skills
            if (skill.plugin_name, skill.name) in SERVICE_GUIDES
        }
        for plan in plugin_plans:
            if plan.name in service_descriptions:
                plan.upstream["description"] = service_descriptions[plan.name]

        plugin_entries = codex_plugins.write_plugins(
            plugin_plans,
            temporary / "codex",
            temporary / codex_plugins.PLUGIN_DIRECTORY,
            UPSTREAM_REPOSITORY,
        )

        plugin_entries.extend(
            codex_plugins.write_hook_plugin(
                skills, temporary / codex_plugins.PLUGIN_DIRECTORY, UPSTREAM_REPOSITORY
            )
        )
        if include_personal:
            plugin_entries.append(codex_plugins.write_personal_plugin(
                temporary / codex_plugins.PLUGIN_DIRECTORY, ROOT / "skills-personal/build.py"
            ))
        if include_noodle:
            plugin_entries.append(codex_plugins.write_noodle_plugin(
                temporary / codex_plugins.PLUGIN_DIRECTORY, ROOT / "LICENSE"
            ))

        claude_manifest_dir = temporary / "claude-code" / ".claude-plugin"
        claude_manifest_dir.mkdir(parents=True)
        (claude_manifest_dir / "plugin.json").write_text(
            json.dumps(
                {
                    "name": "poteto-skills",
                    "version": "1.0.0",
                    "description": "Cursor plugin skills converted for Claude Code.",
                    "author": {"name": "poteto-skills contributors"},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        hashes = generated_file_hashes(temporary)
        manifest = {
            "schema_version": 4,
            "generator": "scripts/build_skills.py",
            "source": UPSTREAM_REPOSITORY,
            "source_revision": revision,
            "skill_count": len(skills),
            "skills": manifest_skills,
            "codex_plugins": plugin_entries,
            "files": hashes,
            "executable_files": executable_files(temporary, hashes),
        }
        (temporary / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (temporary / "manifest.sha256").write_text(
            sha256_file(temporary / "manifest.json") + "\n", encoding="utf-8"
        )
        verify_generated_output(temporary)
        if marketplace_output is None:
            activate_generated_output(temporary, output)
        else:
            marketplace_output.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=marketplace_output.parent) as directory:
                staged = Path(directory) / "marketplace.json"
                codex_plugins.write_marketplace(staged, plugin_entries)
                recorded = json.loads(staged.read_text(encoding="utf-8"))
                if recorded != codex_plugins.marketplace_document(plugin_entries):
                    raise ValueError("invalid staged marketplace")
                activate_generated_output(temporary, output, (staged, marketplace_output))
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    print(f"Built {len(skills)} skills for Claude Code and Codex in {output}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--force",
        action="store_true",
        help="replace recognized generated output even when checksums do not match",
    )
    parser.add_argument(
        "--marketplace",
        type=Path,
        help="write the Codex marketplace catalog here "
        "(default: .agents/plugins/marketplace.json when --output is the repository skills directory)",
    )
    args = parser.parse_args()
    marketplace = args.marketplace
    if marketplace is None and args.output.resolve() == DEFAULT_OUTPUT.resolve():
        marketplace = DEFAULT_MARKETPLACE
    try:
        build(args.source, args.output, force=args.force, marketplace_output=marketplace,
              include_personal=True, include_noodle=True)
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
