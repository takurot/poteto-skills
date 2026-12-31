---
name: noodle
description: Initialize, diagnose, submit and explicitly start a supervised local Noodle project.
disable-model-invocation: true
---

Only use this skill when the user explicitly invokes it. Use the
[project helper](../../scripts/noodle_project.py) with Python 3.12 or newer.
Resolve the helper from this installed package. Pass the target primary
checkout with `--project` before the subcommand.

- `init --codex-dir DIR` creates the managed project configuration and local
  templates. `DIR` contains the supported Codex executable and its companion
  executables.
- `add ID 'Task text'` adds a task. Reuse the same ID when retrying registration.
- `status` reports loop and review state without starting a process.
- `doctor --noodle FILE --codex-home DIR` checks launch conditions.
- `start --noodle FILE --codex-home DIR` starts Noodle in the foreground.
  Run it only on a separate explicit request to start. Stop with Ctrl-C.

Use `$pstack:poteto-mode` in the parent Codex session to plan, register tasks
and review the resulting diff. Noodle runs the task and owns its worktree.
Review the worker branch against the integration branch. The user can submit
approval with `approve ID FULL_REVIEWED_COMMIT`. Noodle requires the approved commit and integration
branch to match, then fast-forwards only to that commit. Never approve for the user.

The helper expects the poteto-skills patched Noodle distribution on macOS
arm64. A normal Noodle release with the same version is unsupported. Supply
an isolated Codex home with an authorized login. The helper does not install
binaries or copy credentials. If validation fails, report the diagnostic.
