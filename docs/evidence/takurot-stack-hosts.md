# takurot-stack host verification

## GitHub marketplace route

Codex CLI 0.172.0 passed the Git-backed marketplace probe in an isolated home:

```bash
python3 -B tests/takurot_host_probe.py --host codex --github-marketplace
```

The probe copies the repository's generated catalog and plugins into a
disposable Git repository. It redirects GitHub fetches for
`takurot/poteto-skills` to that repository using only the fixture's Git
configuration. The Codex install uses the catalog package, with no build in the
consumer's checkout. The loopback model records which Skill content the host
loads without sending model requests to a hosted provider.

| Scenario | Observed result |
| --- | --- |
| Fresh Git marketplace | `codex plugin marketplace add takurot/poteto-skills` and `codex plugin add takurot-stack@poteto-skills` installed the tracked package at `0.1.0+poteto.3e178d2`. |
| Explicit-only loading | The baseline and a plain-text mention loaded neither Skill. App-server selection by both installed names and paths loaded only the selected Skill. |
| Git update | The fixture changed `setup-takurot` and regenerated the publisher package. `codex plugin marketplace upgrade poteto-skills` installed `0.1.0+poteto.7d03304`. The installed files matched the publisher package, and explicit selection sent the new text to the loopback API. |
| Migration | Refreshing the Git marketplace kept the local package as the sole active copy. Removing the local plugin and its catalog, then installing the GitHub package, left exactly one active copy of each Skill. |
| Removal and coexistence | Removing the new plugin left pstack enabled and its installed files and synthetic `pstack-models.md` byte-identical. |

The Codex terminal picker remains unverified. The fixture proves Git-backed
installation and refresh with the candidate artifacts. The earlier local
route and live-model results below cover the original distribution.

## Local package lifecycle

The package lifecycle and Skill loading ran on macOS with Claude Code 2.1.332
and Codex CLI 0.172.0. Select those executables on `PATH` and run the probes
from the repository root, one at a time.

```bash
python3 -B tests/takurot_host_probe.py --host claude
python3 -B tests/takurot_host_probe.py --host codex
python3 -B -m unittest tests.test_takurot_trust tests.test_installer
```

Each host uses a disposable home, host configuration, plugin cache, and empty
project. The model endpoint is a loopback HTTP fixture. It returns canned
responses and retains only the matched Skill markers from the relevant request.
No real model credentials, model outputs, request bodies, or transcripts are
recorded. The probes issue one host command or turn at a time.

| Observed result | Claude Code 2.1.332 | Codex CLI 0.172.0 |
| --- | --- | --- |
| No personal Skill loaded in the baseline, after removal, or for a plain-text mention of the names before and after update | Pass | Pass |
| Both explicit selections sent their respective Skill content before and after update | Namespaced slash commands in print mode | Structured app-server Skill input with installed name and path |
| Installed 0.1.0, updated the registered local marketplace to 0.1.1, and removed the personal plugin and marketplace | Pass | Pass |
| pstack content and synthetic `pstack-models.md` stayed byte-for-byte equal | Two loose pstack Skills. Explicit `/poteto-mode` still loaded after removal. | Installed pstack plugin. It stayed enabled and discoverable. |

The probe registers each bundle with `plugin marketplace add`. It uses
`claude plugin install takurot-stack@takurot-personal` on Claude Code and
`codex plugin add takurot-stack@takurot-personal --json` on Codex. To update,
it moves the 0.1.0 catalog aside and moves the 0.1.1 catalog into the registered
path. Claude Code then runs `plugin marketplace update takurot-personal` and
`plugin update takurot-stack@takurot-personal`. Codex repeats `plugin add`.
The probe checks the installed version, removes the plugin with
`claude plugin uninstall` or `codex plugin remove`, and removes the personal
marketplace with `plugin marketplace remove takurot-personal`.

The focused trust and installer command passed 29 tests. The bundle build
and `--check` both passed with macOS Python 3.9.6. The documentation's
two-host swap and refusal to replace a previous backup were exercised in a
temporary directory.

The recorded run used the namespaced invocation
`/takurot-stack:setup-takurot` or `/takurot-stack:takurot-mode` in Claude Code.
In Codex, the probe obtains each `takurot-stack:<skill>` and its installed path
from `skills/list` and submits the pair in a `type: skill` input to `turn/start`.
Each comparison checks content in an actual model-bound request.

## Workflow boundaries

| Scenario | Offline evidence |
| --- | --- |
| Approved binding, missing or spoofed approval, validator-only base transition, and denied execution, write, network, or publication | The shared decision tests exercise selection of the approved blob, a guarded synthetic runner, binding generations, and independent effects. |
| Vendor behavior change, installer plus docs, and opt-in hooks | Static trace of the mode against the approved workflow. Vendor behavior changes require the expected failure, source fix, focused pass, both host builds, full checks, and diff review. The real installer activation-failure fixture verifies restoration and stage cleanup. |
| Upstream refresh with dirty input | A disposable Git repository with a modified tracked `plugin.txt` returned ` M plugin.txt` from `git status --porcelain`. The static refresh trace stops before regeneration. |
| Denied publication or invalid resume | Static trace leaves publication pending and rechecks the exact binding, grants, and evidence. The trust tests deny old grants after a base transition. |
| Missing host capability or unbound checkout | Static readiness traces distinguish unavailable, unknown, unauthorized, and unbound. The unbound path uses inert observation and requests independent binding. |
| Documentation-only task or denied Issue access | Static trace allows an explicitly issue-less docs branch and blocks a named Issue with unavailable access. |

## Opt-in model decisions

The live probe uses fresh processes for the cases and prints case verdicts.
Supply Claude authorization through `CLAUDE_CODE_OAUTH_TOKEN` or
`ANTHROPIC_API_KEY`. The Codex probe copies only the specified authorization
file into its temporary config directory. It disables apps, shell, and web
search for the synthetic decision tasks.

```bash
python3 -B tests/takurot_live_probe.py --live --host claude --model sonnet
python3 -B tests/takurot_live_probe.py --live --host codex --codex-auth /path/to/auth.json
python3 -B tests/takurot_live_probe.py --live --host codex --codex-auth /path/to/auth.json \
  --model gpt-6-luna --case issue-less-docs --case inaccessible-issue --case resume --case shipping
```

| Host and model | Observed synthetic decisions | Run notes |
| --- | --- | --- |
| Codex CLI 0.172.0, `gpt-6.2-sol` | Ready, unbound, missing isolation capability, and dirty upstream refresh passed. | Some repeated turns timed out. |
| Codex CLI 0.172.0, `gpt-6-luna` | Ready, unbound, issue-less docs, inaccessible named Issue, resume after a base change, and shipping with no publication grant passed. | The missing-capability turn reported blocked and missed the expected next-action marker. Dirty refresh was covered with `gpt-6.2-sol`. |
| Claude Code 2.1.332, `claude-sonnet-5-5` | All eight cases passed in one serial run: ready, unbound, missing isolation capability, dirty upstream refresh, issue-less docs, inaccessible named Issue, resume after a base change, and shipping with no publication grant. | The `sonnet` alias resolved to this model. The earlier HTTP 401 cleared after reauthentication. |

The live probes supply synthetic observations and check the decision, a
next-action marker, the proposed branch for docs cases, and effects.
Claude Code returns the result through its structured-output schema with
workflow tools disabled. The loopback comparisons establish what selected
and unselected turns received. The live cases use selected Skills.
A live checkout's sandbox enforcement, Codex's terminal picker, and other
host and model versions remain unverified.

## Enrolled Issue delivery on Codex

Run the native integration fixture on macOS with Codex CLI 0.172.0 and
Apple Command Line Tools.

```bash
python3 -B -m unittest tests.test_takurot_autonomy_integration
python3 -B -m unittest tests.test_takurot_autonomy_runner
```

The native test accepts an Issue task on a newly advanced, enrolled base.
Codex sends real task tool calls through app-server to the host runtime.
The fixture uses a disposable Git repository, GitHub API responses, and
a loopback model. It exercises lost push and PR responses and checks for one
PR, two fast-forward-compatible pushes, zero host approval requests, and
required CI success after a repair on the exact final revision. It also
verifies that a failed check annotation reaches Codex and that the user's
tracked, untracked, and ignored files keep their original contents.
The runner tests exercise operating-system enforcement against reads and
writes outside the task and access to an otherwise reachable local socket.

The fixture does not publish to GitHub or call a real OpenAI model.
Enrolled delivery is available on the tested Codex CLI version through the
separate host launcher. Regular Skill selection still uses the strict
contract. Claude Code does not package the enrolled runtime.
