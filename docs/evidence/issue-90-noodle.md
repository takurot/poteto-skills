# Noodle delegated local approval

Issue #90 adds a separate delegated path to the supervised Codex integration.
The operator registers one task and a fixed review policy before starting the
loop. The isolated poteto-mode planner can propose the task. An independent
Codex reviewer receives the exact diff after tests and OCR pass. Noodle consumes
the bound result and compares the original ref tip in the Git update transaction.

The build uses the original v0.1.5 source and [launch patch](issue-85-noodle-v0.1.5.patch),
followed by [the delegation patch](issue-90-noodle.patch). The distribution
manifest records the two patch digests and the resulting executable digest.

## Reproduce

Build the distribution with the pinned toolchain and populated module cache as
described in the README, then run the offline repository and native tests. The
native source fixture assumes a checkout at the builder's pinned revision.

```sh
git -C "$noodle_source" apply "$poteto_repo/docs/evidence/issue-85-noodle-v0.1.5.patch"
git -C "$noodle_source" apply "$poteto_repo/docs/evidence/issue-90-noodle.patch"
mkdir -p "$noodle_source/ui/dist/client"
touch "$noodle_source/ui/dist/client/.gitkeep"
(cd "$noodle_source" && go test ./loop ./worktree && go test . -run 'Delegated')
python3 -m unittest tests.test_noodle_delegation tests.test_noodle_review_run
```

Run the isolated macOS smoke with the supported Codex suite, the native OCR
executable, an authorized file-backed Codex login, and the installed poteto-mode
skill. Supply absolute paths. The probe uses a temporary project without
remotes and creates private temporary logins.

```sh
python3 -B docs/evidence/issue-90-probe.py --noodle "$distribution/noodle" \
  --codex "$codex" --ocr "$native_ocr" --auth "$authorized_auth_file" \
  --poteto-skill "$poteto_skill"
```

The probe checks pending-review restoration, silence of the HTTP listener,
rejection of human and ordinary queued approval, the final ref and receipt,
and worktree cleanup. The broker runs the reviewer with a fresh ephemeral
Codex session and compares its decision against the original worker review.

## Verified result

The macOS arm64 run used Codex CLI 0.180.0 and `gpt-6.2-sol`. The isolated
poteto-mode planner rendered a task proposal. One linked-worktree worker
committed the fixture change and reached pending review. The integration ref
still pointed to its original SHA, and the human and ordinary control approvals
were refused. Noodle restored the same worker after restart. One independent
reviewer approved the exact commit after the candidate check and OCR passed.
Noodle advanced the target, recorded the matching receipt, marked the backlog
item complete, and removed the worker branch and worktree. HTTP control stayed
disabled.

The native recovery tests also verified a stale merge lock and a persisted
receipt after ref publication. They also checked that a no-commit worker stays
pending and that cancellation preserves an applied receipt for restart. The
independent offline build matched the tested binary byte for byte. The Codex loopback probe also loaded the generated
plugin only on explicit invocation.

| Input | SHA-256 |
| --- | --- |
| Delegation patch | `8c9e8da8e0b3b44cd1be0ed31170a43c9bdcec3cbc2c09d7c3d5704e81feef84` |
| Tested Noodle binary | `7bcc6db8a8fab2e47bb066af9f75daeade932ea0b2ae6c519505c447b022c37e` |
