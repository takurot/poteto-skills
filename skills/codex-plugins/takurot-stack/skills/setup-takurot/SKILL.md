---
name: setup-takurot
description: Report readiness for the poteto-skills workflow when the user explicitly invokes setup-takurot.
disable-model-invocation: true
---

# setup-takurot

Run only on explicit user invocation. Report readiness using read-only
observations. Keep the checkout, tools, plugin settings, and user configuration
as found. Use no network requests, paid calls, installs, or delegation.

1. Apply the [checkout trust and effects contract](references/checkout-trust.md).
   Compare an independently approved canonical worktree, exact base commit, and
   workflow blob with safe, inert host observations. Report `unbound` when approval
   is missing or outdated. Report a mismatch and request fresh independent
   binding when a worktree, base, or workflow blob differs. Never execute checkout
   code or allow repository hooks, helpers, or configuration to run during this
   diagnosis. If safe observation is impossible, report `unavailable`.
2. Identify the running host and its version when observable. Check current
   read-only inspection, command execution, network and Issue access,
   subagent, and sandbox capabilities against the requested workflow. Use the
   current session's tool list or inert version and capability checks on trusted
   host binaries. A tool listed by the host provides no evidence of a successful
   connection or granted permission. Report unprobed access as `unknown`.
3. Report whether an isolated home, configuration, cache, and synthetic checkout
   can be provisioned for later execution. Include the host's ability to restrict
   filesystem and network access. Inspect existing constraints and prerequisites
   without creating anything. Mark unknown isolation as `unknown`. If policy or
   permission denies an action, report `unauthorized` even if the tool exists.
4. Report each check with its observed evidence and next action. Use
   `unavailable` for a missing prerequisite, `unknown` when an observation could
   not establish the result, and `unauthorized` when permission is absent or
   denied. For an unbound checkout, request the independently verified binding.
   For a missing prerequisite, name what the user needs to supply or enable.
   If the requested prerequisites are ready, point to the host's explicit
   `takurot-mode` invocation and any separate grants still needed. Readiness
   grants no trust or permission.

In the Codex package, the trusted installed `runtime/autonomy.py status` reports
local enrollment and runner and Codex binary availability. This read-only
check leaves provider access unknown and does not activate enrollment. Use the
enrollment status alongside the strict checkout observations above.

For model configuration, direct the user to invoke `setup-pstack` separately
on their host. That workflow overwrites the shared per-host pstack model file.
Do not read, copy, or write that file on the user's behalf.
