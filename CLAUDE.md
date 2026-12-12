# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

poteto-skills converts Skills from the upstream `cursor/plugins` repository into Claude Code and Codex formats, and ships an installer (`install.sh`). Nearly everything under `skills/` is **generated output**. `docs/WORKFLOW.md` is the authoritative contributor procedure (scoping, gates, definition of done); read it before non-trivial work. `README.md` / `README_JP.md` are the public contract and must be kept in sync (English / Japanese, same commands).

## Commands

```bash
python3 -m pip install --requirement requirements.txt

# Full unit suite (what CI runs) and a single module/test
python3 -m unittest discover -v
python3 -m unittest tests.test_converter
python3 -m unittest tests.test_converter.<Class>.<test_name>

# Static checks
python3 -m py_compile scripts/build_skills.py scripts/validate_generated.py
shellcheck install.sh && find skills -type f -name '*.sh' -print0 | xargs -0 shellcheck
python3 -m json.tool skills/manifest.json >/dev/null
python3 scripts/validate_generated.py skills

# Regenerate (needs the ignored upstream clone at ref/plugins, at the pinned revision)
python3 scripts/build_skills.py --source ref/plugins --output skills
# For any output dir other than skills/, pass --marketplace <file> to both build and validate

# Converted `statechart` Skill ships its own Node suite that unittest does NOT run.
# Run it after any change that regenerates that Skill (Node 22.18+; downloads TLC jar, needs elan for --lean):
scripts/test_statechart.sh --tlc --lean [--host claude-code|codex]
```

Without `--tlc` / `--lean`, tests needing TLC or Lean skip silently; with the flags a skip is a failure.

## Architecture

- **`scripts/build_skills.py`** is the converter and the place conversion policy lives. It reads only the Skill directories each upstream `plugin.json` declares, normalizes frontmatter, rewrites `.cursor/skills/` paths per host, bundles Cursor agent definitions under `references/cursor-agents/`, rewrites links that leave a Skill folder to permalinks at the pinned revision, and fails closed on bad manifests, unsafe paths, symlinks, or missing MIT licenses. `scripts/adapters/pstack-codex.md` is the Codex adapter bundled into every pstack Skill.
- **`skills/`** (generated, protected by `manifest.json` + `manifest.sha256`; a normal rebuild refuses modified/added/missing files; use `--force` only to replace a recognized generated tree):
  - `claude-code/skills/` — Claude Code Skills (parent dir is a validatable plugin)
  - `codex/` — Codex Skills with `agents/openai.yaml`
  - `codex-plugins/<plugin>/` — the same Codex Skills packaged one plugin per upstream plugin, listed in `.agents/plugins/marketplace.json` (also generated). Plugin versions are `<upstream version>+poteto.<hash>`.
  - `codex-hooks` plugin is the exception: built from `scripts/codex_hooks/`, ships only `.codex-plugin/plugin.json`.
- **`skills-personal/`** — hand-authored `takurot-stack` (`takurot-mode`, `setup-takurot`) sources in `src/`, shared trust contract in `src/shared/`, built by `skills-personal/build.py`. The generator emits the Codex package into `skills/codex-plugins/takurot-stack/` as a `personal` variant; the Claude Code build is a local versioned bundle (see README). Its runtime tests live in `tests/test_takurot_*.py`.
- **Upstream pin**: `source_revision` in `skills/manifest.json` is repo-wide, not per plugin. CI (`.github/workflows/validate.yml`) clones `cursor/plugins` at that revision, rebuilds into a temp dir, and `diff -qr`s against the committed tree, so a hand edit under `skills/` fails CI. Fix the converter, upstream source, or personal source instead.
- `ref/` (upstream clone) and `temp/` are gitignored and user-owned.

## Workflow conventions

- Branches: `issue/<N>-<short-desc>` (or `docs/<topic>`); Conventional Commits; PRs reference the Issue. The owner merges, not the agent.
- Upstream refresh = move `source_revision`, regenerate both hosts + marketplace, update Skill counts/pstack version/permalink in **both** READMEs, and check the new tree against `tests/test_skill_links.py`. Pick a pin that passes that check rather than blindly taking upstream HEAD.- **Version tags**: a git tag records which pstack version a main commit tracks. The name is exactly pstack's `plugin.json` version, with no `v` prefix (`0.15.46`, `0.15.51`). Tag only after the refresh PR is merged, on the merge commit of `origin/main` (whose `manifest.json` `source_revision` must be the pin you used), as an annotated tag. Use the message `Tracks pstack <version> (cursor/plugins <source_revision>)`. Then `git push origin <version>`. Tags are not moved or deleted. If pstack's version does not change (a pin move within the same version, or a repo-only change), do not create a tag. Tags say nothing about repo-authored changes (installer, `takurot-stack`, docs); only pstack refreshes get one.
- Converter/installer changes are test-first and need regression tests; fixtures use synthetic plugins and temp dirs, never `~/.claude`, `~/.codex`, or a live upstream checkout.
- Never claim a hook, MCP server, model, or subagent works on a host unless verified live; a synthetic hook payload is not a live Codex continuation.
- Same-pin rebuilds must be byte-identical (WORKFLOW §6.3 determinism check).
