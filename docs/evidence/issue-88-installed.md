# Noodle installed integration verification

The macOS arm64 run used Codex CLI 0.180.0 and `gpt-6.2-sol`. It installed
`noodle@poteto-skills` version `0.1.0+poteto.9a584b0` from a staged catalog.
The installed helper used the poteto-skills patched Noodle v0.1.5 from
upstream commit `eaa1d5cce36f73e33e81d4855bb2fc47e33d0b24`.

| Input | SHA-256 |
| --- | --- |
| [Maintained patch](issue-85-noodle-v0.1.5.patch) | `c415311fdbe85e076ba1788015e0e868d82a6c00dcdb784571d03926e126ce07` |
| Noodle binary | `a8bbba6708106d19b204f05aadcd4dc06489766f40e6d276f9abbc544a736632` |

The independent direct build and distribution builder produced identical
executable bytes. The fake launch, Codex native sandbox, graceful stop and
hard-kill recovery probes passed on those bytes. An unpublished worker
commit could be recovered to a detached worktree. Restart before publication
used a fresh worker and did not automatically restore the original commit
to review.

Canonical generation and the staged catalog matched byte-for-byte. The
packaged skill loaded only with explicit selection in the isolated Codex
loopback probe. The staged installation resolved the packaged helper and
templates. The 121 flat skills per host remained unchanged.

The real run used a remote-free fixture and separate marketplace and worker
homes. The worker login was a private copy inside the fixture. The
production helper verified the binaries and staged the approved bytes
outside the project. The Noodle HTTP control server had no listener.
The user-facing terminal workflow was exercised through the installed helper:

```text
Noodle plugin installed from the staged catalog.
Initialization, readiness and idempotent task submission passed.
One linked-worktree commit reached review with main unchanged.
Restart, explicit approval, target-only merge and cleanup passed.
```

The approval named the exact reviewed commit and integration branch.
Noodle rejected a moved worker branch, wrong target and diverged history
in focused Go tests. The live fixture recorded one worker session and one
backlog item, moved only the integration ref after approval, and removed
the completed worktree. The fixture and the temporary login copy were removed.

The repository suite passed 253 tests with 3 skips. The affected Noodle Go
packages and generated-output validator passed. The stock v0.1.5 schema
test failure is tracked in the separate local verification record.

## Reproduce

Build the distribution as documented in the README, then generate a staged
catalog into a new directory using the pinned Cursor source. Run the
credential-free installed selection probe before the live smoke.

```sh
python3 -B scripts/build_skills.py --source "$cursor_source" --output "$catalog/skills" --marketplace "$catalog/.agents/plugins/marketplace.json"
python3 -B -m tests.noodle_host_probe "$catalog"
python3 -B docs/evidence/issue-88-installed-probe.py --catalog "$catalog" --noodle "$distribution/noodle" --codex "$(command -v codex)" --auth "$authorized_auth_file"
```
