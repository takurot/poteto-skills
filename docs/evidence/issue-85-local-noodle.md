# Issue 85. Local Noodle patch on macOS

The local prototype applies to Noodle v0.1.5 at
[`eaa1d5cce36f73e33e81d4855bb2fc47e33d0b24`](https://github.com/poteto/noodle/tree/eaa1d5cce36f73e33e81d4855bb2fc47e33d0b24).
I selected the release pin named in issue #85 so its stock behavior can be
compared with the existing [offline baseline](issue-85-noodle-codex.md).
The patched local macOS arm64 smoke passed. It used Codex CLI 0.180.0
and `gpt-6.2-sol`. The stock upstream release still uses its original launch path.
poteto-skills maintains the patched build used by the [installed integration](issue-88-installed.md).

## Reproduce

Use macOS with Apple Git, Python 3.11 or later, Go 1.25 or later, and Codex
CLI 0.180.0. Verification used Go 1.27.5. Create a scratch clone and apply the
[local patch](issue-85-noodle-v0.1.5.patch). The empty UI asset satisfies the
embed directive for the probe build.

```sh
evidence="$PWD/docs/evidence"
scratch="$(mktemp -d)"
git clone https://github.com/poteto/noodle.git "$scratch/noodle"
git -C "$scratch/noodle" checkout --detach eaa1d5cce36f73e33e81d4855bb2fc47e33d0b24
git -C "$scratch/noodle" remote remove origin
git -C "$scratch/noodle" apply --check "$evidence/issue-85-noodle-v0.1.5.patch"
git -C "$scratch/noodle" apply "$evidence/issue-85-noodle-v0.1.5.patch"
mkdir -p "$scratch/noodle/ui/dist/client"
touch "$scratch/noodle/ui/dist/client/.gitkeep"
(cd "$scratch/noodle" && go test ./dispatcher ./config ./loop)
(cd "$scratch/noodle" && go build -o "$scratch/noodle-patched" .)
python3 -B "$evidence/issue-85-patched-probe.py" "$scratch/noodle-patched" \
  --native-codex "$(command -v codex)"
```

The optional live run repeats the fake and native offline gates first.
Supply an authorized file-backed Codex login and an available model. The
probe uses a mode-0600 copy inside a temporary home. It seeds one work order
and uses a deterministic scheduler so only the worker calls the model.
Standard output contains gate results. The temporary logs, prompts, and
credentials stay inside the fixture and are removed at exit.

```sh
python3 -B "$evidence/issue-85-patched-probe.py" "$scratch/noodle-patched" \
  --native-codex "$(command -v codex)" \
  --live-auth "${CODEX_HOME:-$HOME/.codex}/auth.json" --live-model gpt-6.2-sol
```

## Boundary tested

- The launcher requires an explicit regular executable, one operator-provided
  trusted Skill root, and a separate Codex home. Unknown settings in a Codex
  project, provider fallback, arbitrary extra arguments and inherited
  request environment, generated bootstrap instructions, and worktree aliasing
  fail closed. With Codex as the project default, the process dispatcher rejects
  other providers and the loop omits Sprites.
- The launcher uses Codex's native Seatbelt permission profile and
  on-request approvals. It grants the scheduler only the orders-next file
  for writes. A worker gets its checkout and a private Git transaction with
  its own ref, index, and object store per dispatch. The common store, actual
  linked-worktree metadata, primary branch, and control files remain read-only.
  After the worker exits, Noodle verifies the private objects and publishes
  the worker ref. Only explicit approval moves the integration ref.
- A nested macOS Seatbelt experiment was rejected with
  `sandbox_apply: Operation not permitted`. The prototype therefore uses a
  single native Codex policy. The fake independently tests its generated
  write scopes with Seatbelt. `codex sandbox` replays the same profile offline
  and verifies denial of protected writes and a linked-worktree commit.
- The offline runner tests the failed initial worker and the acknowledged
  requeue. Different worker launches receive different private object stores.
  It rejects a missing executable, argument overrides, unknown launch settings,
  a misspelled provider, and a missing trusted scheduler. Both Git fixtures
  run without remotes.

## Verified results

The first successful local smoke used patch SHA-256
`8cd89a8c211e651b4d7dc4051838cece76a4f517c5f4ee6bde68eff720c423af`.
The current saved patch includes the approval guards verified in the installed integration.
`go test ./dispatcher ./config ./loop` passed. The root package reported
missing schema metadata for `orders[].stages[].extra{}[]` in
`TestRunSchemaOrdersOutputsMarkdown` under Go 1.27.5. The same test failed
with the same message in an unpatched checkout of v0.1.5.

```text
Fake gate passed: schedule, worker, acknowledged requeue, Git boundaries, configuration rejection.
Codex native permission profile passed offline shell checks and linked-worktree commit.
Live Codex left one harmless commit pending review. Primary ref unchanged.
Restart preserved the review without a duplicate. Approval updated main and removed the worktree.
```

On initial start and restart, the listener was bound to IPv4 loopback. The
restarted loop returned the same pending session over its snapshot API.
The explicit fixture approval was acknowledged before the check of the
updated integration ref. The ref diff contained exactly the expected file.
The merged commit was readable from the common Git database, and the
repository passed Git's connectivity check. The fixture had no remotes.

## Review scope

OCR found that a shared Git alternate and a worker-writable linked ref could
expose unfinished objects to other Git processes. The patch now keeps the
ref and index private during execution and publishes the worker branch from
the trusted loop. Before publishing it, the loop rejects non-regular private
Git entries and verifies that the commit descends from the assigned base.
The launcher verifies the assigned checkout and the reverse Git worktree
link, rejects ambiguous provider keys, and keeps automatic repair from
starting Codex. The v0.1.5 loop also needed an explicit review guard for
Codex stages in supervised mode.

## Recovery before publication

Run the recovery probe against the same patched binary.

```sh
python3 -B "$evidence/issue-85-patched-probe.py" "$scratch/noodle-patched" --recovery-only
```

The probe used a fake Codex under Seatbelt. It paused the worker after its
private commit and before it sent a completion event. It tested graceful
shutdown and SIGKILL of the Noodle leader, with the harness stopping any
remaining worker processes before restart.

Both cases preserved `main` and left the private commit unavailable in the
common Git store. There was no pending review for the interrupted commit.
Restart dispatched a new worker in both passing runs. The replacement used
a fresh private transaction, and its intentional failure removed the worker
branch. The original private commit remained readable. Exporting it with
`git format-patch` and applying it with `git am` to a separate detached
worktree recovered the exact fixture file without moving `main`.

Automatic recovery of the original commit into the review queue did not
occur. The crash probe used no live model. The real Codex smoke above covers
restart after a review is already pending.

## Implementation sequence for #84 and #86–88

The latest upstream release is still v0.1.5, and upstream main is still
`82d2921c52370f23f29086de81ccfb600939c037`. Both are the revisions from
the stock-launch investigation. The local patched binary also prints
`v0.1.5`. Version output alone therefore cannot authorize a launch.

1. **#85 launch contract.** Select a maintained distribution of the
   sandboxed launcher. Record its immutable source revision, artifact
   identity, supported macOS and Codex versions, and the trust boundary
   exposed to the plugin. Re-run the fake and native gates and a real
   supervised review on that exact artifact. The existing patch and probes
   are the implementation and verification inputs for this step. For
   recovery, document that an interrupted worker can be rerun and its
   original private commit can be recovered manually. Keep automatic
   restoration of that commit out of the supported contract until it is
   implemented and tested.
2. **#86 project commands.** Author the explicit-only skill and a
   project-scoped helper. Have the launch command verify the binary
   against the supported artifact before execution, then validate the
   actual checkout, integration branch, runtime, supervised mode, concurrency
   and trusted skills. Keep initialization and backlog operations local.
   Check all target paths before writing, reuse compatible assets, and
   serialize backlog updates with a durable caller-provided operation ID.
   Test conflicts, interruption, retries and launch refusal using a fake
   CLI, with the helper's publish and start decisions under test.
3. **#87 generated plugin.** Feed the authored source through the existing
   converter and validator as a Codex-only package. Register one skill.
   Bundle the scheduler and worker as templates. Test package containment,
   the executable bits, content-derived versioning and byte-identical
   regeneration. Install from a staged local catalog into an isolated
   `CODEX_HOME` and verify explicit invocation and asset resolution.
4. **#88 installed end-to-end.** Use that staged install and the verified
   binary in a remote-free repository. Verify initialization, repeated task
   submission, explicit start, status, one linked-worktree commit, review
   across restart, approval, the intended ref update and cleanup. Record
   sanitized results and update both READMEs with the same commands.
   Keep logged-in smoke tests separate from offline CI.

poteto-skills now maintains the patched source build. The distribution
builder and the project helper pin the same executable digest. See the
[installed verification record](issue-88-installed.md) for steps 2–4.

The patch applied cleanly to a fresh checkout of the release pin. With Go
1.27.5, a fresh Go home and module downloads disabled, the targeted Go
suites passed and the rebuilt binary printed `v0.1.5`. The fake,
native-shell and both pre-publication recovery probes passed again.

## Compare release artifacts without running them

Use the [read-only artifact check](issue-85-artifact.py) with Python 3.11 or
later. Obtain the expected SHA-256 from trusted metadata outside the project.
A match identifies the bytes read from the opened file. The check does not
establish who published those bytes or authorize a subsequent launch.

```sh
python3 -B docs/evidence/issue-85-artifact.py /path/to/noodle "$expected_sha256"
python3 -B -m unittest tests.test_noodle_artifact_probe
```

Before the exact-approval changes, two fresh macOS arm64 checkouts of the pinned source built with
`go build -trimpath -buildvcs=false` and Go 1.27.5 produced the same
local SHA-256
`2ce43e02cebc76ed337e1736d81377bcb83fb588bb606a56c45f5a9c85839e81`.
The check accepted one rebuilt executable and refused the stock-built
candidate without executing it. The accepted build passed the fake and
Codex native sandbox probes. This digest records the local experiment.
