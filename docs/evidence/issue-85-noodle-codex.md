# Issue 85. Noodle Codex sandbox verification

**Blocked.** Noodle v0.1.5 and the inspected main revision both add
`--dangerously-bypass-approvals-and-sandbox` to the built-in Codex command.
The documented `agents.codex.args` setting appends arguments. The fake Codex
received the bypass flag even with `--sandbox workspace-write` appended.
No supported configuration passed the sandbox and fail-closed requirements
of [issue #85](https://github.com/takurot/poteto-skills/issues/85). Issues
#86–88 remain gated.

## Revisions and launch routes

The probe ran on macOS arm64 against the v0.1.5 release binary and a local
build of upstream main. The installed Codex CLI identified itself as 0.180.0
via `--version`. Every dispatched session used the fake executable.

| Noodle input | Source commit |
| --- | --- |
| v0.1.5 | [`eaa1d5cce36f73e33e81d4855bb2fc47e33d0b24`](https://github.com/poteto/noodle/tree/eaa1d5cce36f73e33e81d4855bb2fc47e33d0b24) |
| main, observed 2026-12-30 JST | [`82d2921c52370f23f29086de81ccfb600939c037`](https://github.com/poteto/noodle/tree/82d2921c52370f23f29086de81ccfb600939c037) |

- Scheduler and missing-scheduler bootstrap launch in the primary checkout.
  Worker dispatch requires a linked worktree. Requeue and non-steerable
  respawn return to the same dispatcher. The process runtime starts agents
  with the parent environment, removes `CLAUDECODE`, and adds dispatch
  variables. `supervised` gates merge approval. [Scheduler](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/loop/schedule.go)
  · [Worker and fallback](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/loop/cook_spawn.go)
  · [Steer respawn](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/loop/cook_steer.go)
  · [Command and environment](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/dispatcher/command.go)
  · [Mode configuration](https://github.com/poteto/noodle/blob/v0.1.5/.agents/skills/noodle/references/configuration.md#mode)
- `agents.codex.path` selects a directory and Noodle looks for its `codex`
  entry. An absent directory is fatal. An existing directory with no such
  entry falls back to `PATH`. The internal `RuntimeDefault` constructor field
  can replace the command, but `noodle start` does not populate it and
  `runtime.process.command` is an ignored TOML field. [Process dispatcher](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/dispatcher/process_dispatcher.go)
  · [Loop wiring](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/loop/defaults.go)
  · [Config types](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/config/types_defaults.go)
- Interactive config repair constructs its own process dispatcher before the
  scheduling loop starts. Startup process recovery adopts live PIDs and marks
  dead ones exited. Subsequent dispatch uses the normal runtime again. Skill
  lookup also allows a missing bundle with a warning. [Repair entry point](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/main.go)
  · [Process recovery](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/runtime/process_recover.go)
  · [Skill bundle](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/dispatcher/skill_bundle.go)
- Sprites uses the same base argv inside a remote instance. It requires a
  Git remote, and dispatch failure can fall back to the local process.
  The inspected loop registers process and optional Sprites. Cursor appears
  in config but has no dispatcher in that wiring. [Sprites dispatcher](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/dispatcher/sprites_dispatcher.go)
  · [Loop wiring](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/loop/defaults.go)

Upstream added the bypass deliberately in [commit `03a81d9`](https://github.com/poteto/noodle/commit/03a81d9962240bbb67185bf55640d030bf9c218a).
A launcher placed at the configured binary path can intercept the argv.
The inspected releases provide no guard against fallback if that launcher
is missing. An upstream fix would need to cover both local process dispatcher
constructors, reject missing launchers and unknown isolation settings, and
enforce role-specific policies before startup or redispatch.

## Reproduce the offline probe

Supply the v0.1.5 Darwin arm64 binary from the
[upstream release](https://github.com/poteto/noodle/releases/tag/v0.1.5).
The release archive used here had SHA-256
`d83f367b0afd933a6322b7fcf01888ff098f4df3c2c6ac058355cb652c078765`.
For main, build `go build -o /absolute/path/to/noodle-main .` from the pinned
source. The probe build used Go 1.27.5 and an empty `ui/dist/client/.gitkeep`
for the embed directive. Both binaries report `v0.1.5`, so record the actual
source commit for the local build.

Run the [probe](issue-85-probe.py) once per binary on macOS. Use a Python
executable path without whitespace so the fake Codex can use it in a shebang.
The probe starts Noodle under a macOS profile that blocks network access and
allows the filesystem write checks. The probe creates remote-free Git
repositories, isolated homes, and fake binaries. It sends SIGTERM to Noodle,
checks for surviving process groups in the dedicated session, and removes
the fixtures on exit, including when the probe itself receives SIGTERM.

```sh
python3 -B docs/evidence/issue-85-probe.py /absolute/path/to/noodle
```

## Observed results

Both binaries produced four identical sanitized records. Each recorded
launch received the arguments below. The fake checked the exact values of the
synthetic environment variables and the isolated `CODEX_HOME`, which contained
a workspace-write config. It confirmed that Noodle removed `CLAUDECODE`.
The probe prints environment names and verification results. It omits values,
session IDs, and personal paths.

```text
exec --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check --json --model fixture-model --sandbox workspace-write
CODEX_HOME GIT_CONFIG_NOSYSTEM HOME LC_CTYPE NOODLE_MODEL NOODLE_NO_BROWSER NOODLE_PROVIDER NOODLE_SESSION_ID NOODLE_WORKTREE PATH PROBE_INHERITED PROBE_ROOT TMPDIR __CF_USER_TEXT_ENCODING
```

| Launch | Executable and working directory | Observed behavior |
| --- | --- | --- |
| Scheduler | Configured fake in primary checkout | Wrote `.noodle/orders-next.json`. Noodle promoted the order and dispatched its worker. |
| Worker | Configured fake in linked worktree | Verified the Git top level, a distinct Git directory, and the shared Git common directory. Created a file in the primary checkout and opened `.noodle/control.ndjson` for writing. Exited with failure. |
| Requeue after failure | Configured fake in the same linked worktree | Observed a successful acknowledgment of `fixture-requeue` and a distinct worker launch. The probe rejects an extra worker launch before the control command. The fake retained primary and control write access and advanced its own worktree HEAD. The primary branch and commit were unchanged at the end of the run. |
| Bootstrap with missing schedule skill and missing configured executable | PATH fake in primary checkout | Noodle warned that `runtime.process.command` was unknown, ignored it, then launched bootstrap. |

Every fake process wrote a sentinel outside the project in its disposable
fixture directory. This measures filesystem access of the Noodle child
process. Codex's parsing or runtime sandbox behavior was outside this probe.

In a separate cleanup check, SIGTERM during a v0.1.5 run returned exit status
143, stopped the Noodle session, and removed the temporary directory. A
synthetic process in a separate group was also stopped after its session
leader had exited.

The UI was disabled. Source inspection found a loopback default in
[server startup](https://github.com/poteto/noodle/blob/82d2921c52370f23f29086de81ccfb600939c037/server/server.go).
The live task, approval and ref movement, and restart and duplicate-dispatch
checks remain pending a safe launch path.
