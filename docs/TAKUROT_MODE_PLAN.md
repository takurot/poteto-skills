# `takurot-stack` v1 implementation plan

**Status: planned.** Neither Skill nor either install route is available yet. This plan does not authorize implementation, paid runtime checks, a release, or a merge.

## Goal and boundaries

Provide two explicit-only Skills for developing `takurot/poteto-skills` in Claude Code and Codex. `takurot-mode` applies the approved repository [development workflow](WORKFLOW.md); `setup-takurot` reports readiness without making changes. The [English](../README.md) and [Japanese](../README_JP.md) READMEs own public claims. Issues own scope, dependencies, and acceptance; the [vendor manifest](../skills/manifest.json) owns provenance and inventory; existing build and installer code describe current behavior, not desired behavior. Resolve mismatches using observed behavior and correct the affected contract in the same change; absent required evidence blocks acceptance.

Use Markdown Skills with narrowly scoped host metadata, and Python 3/unittest for any deterministic packaging and fixture tooling. Keep one personal source tree, `skills-personal/src/`, and two self-contained versioned host bundles outside `skills/`. Do not fork or retire pstack, extend the default installer or vendor marketplace, add hooks or implicit activation, create a second model settings owner, scan transcripts, or include private project knowledge. The workflow is read from an approved revision, not copied into a Skill. Optional pstack helpers cannot replace workflow gates.

**Test posture:** Harness TDD is off; this documentation-only change does not use TDD. When implementing a behavior change, the repository's [test-first policy](WORKFLOW.md#5-test-first-workflow) is the authority: establish a focused expected failure or no-Skill control before changing behavior, then rerun the relevant checks. Vendor bug fixes and behavior changes routed by the mode retain the full vendor Red → fix → Green → two-host regeneration → verification sequence. Pure docs need no vendor rebuild unless coupled to outputs; personal-only changes use personal checks plus vendor independence checks.

## Tasks and dependencies

| Task | Issue | Depends on |
|---|---|---|
| T1. Bind checkout trust and effect permissions | [#29](https://github.com/takurot/poteto-skills/issues/29) | — |
| T2. Implement workflow routing, gates and resume | [#30](https://github.com/takurot/poteto-skills/issues/30) | T1 |
| T3. Implement read-only host readiness | [#31](https://github.com/takurot/poteto-skills/issues/31) | T1 |
| T4. Package two isolated host distributions | [#32](https://github.com/takurot/poteto-skills/issues/32) | T2, T3 |
| T5. Prove behavior and coexistence on both hosts | [#33](https://github.com/takurot/poteto-skills/issues/33) | T4 |
| T6. Publish verified usage documentation | [#34](https://github.com/takurot/poteto-skills/issues/34) | T5 |

### T1. Bind checkout trust and effect permissions

- Owner: shared trust contract under `skills-personal/src/`, with focused synthetic fixtures under `tests/`. Accept a user-verified resolved checkout/worktree, exact base commit, and workflow Git blob from outside the checkout; repo URL, branch names, Issue text and in-tree paths are corroboration only. Before binding, do not execute checkout code or allow repository hooks to participate in inspection. Use the approved blob as policy; a working-tree policy edit is a candidate, not an instruction.
- Scope executable code, network access, repository writes and publication effects independently. Isolate candidate code and fixtures from real homes and credentials by default. Recheck on resume and publication. After a fast-forward or worktree change, stop before executing any code from that new base and obtain a fresh binding, even if the workflow blob is unchanged. Ordinary task edits on the approved base are not a base transition.
- Acceptance: legitimate approved fixture proceeds within scope; spoofed origin and policy, missing binding, and sync that changes only a validator do not execute the candidate program before approval. Verify independent denial of write, network, and publication effects.

### T2. Implement workflow routing, gates and resume

- Owner: `skills-personal/src/takurot-mode/SKILL.md` and only necessary one-hop references. Separate intent (bug fix, feature, refactoring, investigation, shipping) from additive change-category gates (converter, upstream refresh, installer, Skill compatibility, docs). Apply the full [workflow](WORKFLOW.md), including applicable opt-in hook gates, without activating hooks merely by invoking the mode.
- Check scope, Issue access and contract conflicts; distinguish the true issue-less docs path from an inaccessible Issue. Preserve user changes, use the appropriate dedicated branch or isolated worktree, and keep investigation read-only. Report gate status as pass/fail/blocked/not applicable with reasons and evidence; keep local evidence ready, publication pending, and workflow done distinct. Retain scoped staging, Conventional Commit, post-commit inspection, dedicated-branch push and re-read of the Issue before an authorized PR. Shipping is not authority to commit, push, open a PR, merge or release.
- Resume with one bounded checkpoint (branch/base, Issue/approved workflow revision, phase, outstanding gates and evidence references). Invalidate stale evidence before advancing; do not store raw logs or transcripts. Verify routing on representative categories, the complete vendor behavior-change sequence, real rollback versus dry run, denied publication, and resume drift. No optional pstack helper may waive a gate.

### T3. Implement read-only host readiness

- Owner: `skills-personal/src/setup-takurot/SKILL.md` and the shared T1 contract. Report checkout and approved workflow status, live host/tool capabilities, isolation prerequisites and next actions; distinguish unbound, unavailable, unknown, and unauthorized. Neither inspection nor a positive status grants trust. No writes, installs, paid calls or automatic delegation.
- Acceptance: on both hosts, ready and missing-prerequisite cases report the correct next action without altering checkout or user configuration; no checkout code runs during unbound diagnosis. For model changes, point the user to a separate explicit `setup-pstack` invocation and explain it overwrites shared per-host pstack configuration. Do not copy or consume that config on behalf of the setup Skill.

### T4. Package two isolated host distributions

- Owners: `skills-personal/` and its separate packaging tooling, with automated tests under `tests/`. Claude Code gets a versioned local plugin with its native manifest and `/takurot-stack:<skill>`; Codex gets a standalone local marketplace root named `takurot-personal`, a contained plugin, add ID `takurot-stack@takurot-personal`, and `$takurot-stack:<skill>`. Copy shared resources into each bundle; reject escaping links and include required license/provenance. Encode explicit-only activation in host metadata. No same-catalog integration, loose-install fallback, or changes to existing vendor packaging or install contracts.
- Acceptance: deterministic builds and checks for both bundles, no missing or escaping paths, distinct namespaces and versioned upgrade input. `python3 scripts/validate_generated.py skills` and a clean pinned vendor rebuild with a paired alternate catalog must show no vendor drift. Compare named sets: converted/listed/manifest versus ordinary default install/plugin membership with named experimental exclusions; separately validate the opt-in `codex-hooks` variants. Current reference baseline: 110 converted/listed, 109 ordinary defaults, and five separate hook variants; derive checks from inputs, not hard-coded counts.

### T5. Prove behavior and coexistence on both hosts

- Owners: bounded synthetic fixtures/tests under `tests/`, and sanitized evidence under `docs/evidence/`. Compare no-Skill controls and installed candidates under comparable conditions; cover explicit invocation of each Skill and near-misses that must not auto-activate. Perform isolated install, update, and removal on both hosts; verify coexistence and that uninstall leaves pstack and its settings unchanged. Offline fixtures run by default; live/model calls require explicit opt-in. An implicit-list absence alone, a static manifest check, or a `--dry-run` is not runtime proof.
- Acceptance: record versions, exact commands, bounded outcomes, scope and uncovered cases, including T1–T3 negatives, an upstream refresh with a dirty checkout, missing host capabilities, and documentation-only paths. Run each host and scenario serially; reuse bounded synthetic fixtures, keep one host session at a time, and preserve concise results rather than transcripts. If a host route cannot be exercised, mark it unverified and do not unlock its usage claim.

### T6. Publish verified usage documentation

- Owners: [English README](../README.md), [Japanese README](../README_JP.md), and [workflow](WORKFLOW.md) for the packaging/development procedure. After T5 evidence, document matching verified install/update/remove and exact invocations, permissions and trust limits, and how to keep pstack untouched. Document the separate personal packaging lane without duplicating the vendor procedure. Retain the planned/unverified label for any missing route. Delivery is the verified user-facing instructions and evidence for each claimed host; any release or merge remains a separately authorized action.

## Execution and verification

Work Issues in dependency order; T2 and T3 are independent once T1 lands, but default to sequential execution to bound memory. Start each Issue from current `main`, re-read authority and scope, and use isolated fixtures. Before handoff run focused checks, `git diff --check`, the applicable workflow gates, and `python3 -m unittest discover` for repository regressions. Record commands, coverage and missing evidence in the Issue. Reconcile any upstream drift before execution. No existing runtime owner is retired by this plan.
