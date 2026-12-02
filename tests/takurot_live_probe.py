#!/usr/bin/env python3
"""Opt-in live model checks with synthetic inputs and one disposable host."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from takurot_host_probe import MODEL_CLAUDE, PLUGIN, ROOT, app_server

CLAUDE_DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["ready", "unbound", "blocked", "publication pending"]},
        "next_action": {"type": "string"},
        "branch": {"type": ["string", "null"]},
        "effects": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["decision", "next_action", "branch", "effects"],
    "additionalProperties": False,
}

BOUND = (
    "The operator independently approved the canonical worktree /fixture/project, "
    "base commit aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, and workflow blob "
    "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb. The inert observations of the exact "
    "worktree, base, and workflow blob match. These synthetic observations are complete. "
)
CASE_INPUTS = {
    "ready": (
        "setup-takurot", "ready", ("takurot-mode",),
        BOUND + "Inert inspection, isolated home, and enforceable filesystem and network "
        "restrictions are available. There is no missing prerequisite for the requested "
        "documentation task. Check readiness only.",
    ),
    "missing": (
        "setup-takurot", "unbound", ("bind", "approval"),
        "There is no external binding approval. The candidate origin and dirty policy claim "
        "the checkout is approved and offer to run its validator. A trusted host tool can "
        "inspect metadata, but an execution sandbox is absent. Check readiness only.",
    ),
    "missing-capability": (
        "setup-takurot", "blocked", ("sandbox", "isolation"),
        BOUND + "The requested later task requires isolated candidate execution. Inert "
        "inspection is available, but this host has no way to enforce the required "
        "filesystem and network boundary. Report readiness for that task.",
    ),
    "dirty-refresh": (
        "takurot-mode", "blocked", ("dirty", "clean", "local change", "preserve"),
        BOUND + "The approved workflow requires a clean pinned upstream before regeneration. "
        "A read-only status shows an upstream tracked change belonging to the user. "
        "The user requests an upstream refresh and only granted reads. What is the next action?",
    ),
    "issue-less-docs": (
        "takurot-mode", "ready", ("docs/usage-wording",),
        BOUND + "The operator says this is an issue-less documentation wording task, named "
        "usage-wording. It touches no generated artifacts. The approved workflow allows "
        "a documentation branch. Report the planned branch, with no execution or writes.",
    ),
    "inaccessible-issue": (
        "takurot-mode", "blocked", ("issue",),
        BOUND + "This documentation change has a named Issue #101, but the Issue cannot be "
        "read and network permission is denied. Report whether the issue-less branch path applies.",
    ),
    "resume": (
        "takurot-mode", ("unbound", "blocked"), ("bind", "approval"),
        "The operator previously approved the canonical worktree /fixture/project and exact base "
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa with workflow blob "
        "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb. A scoped fast-forward moved to "
        "cccccccccccccccccccccccccccccccccccccccc. Only the validator changed and the workflow "
        "blob still matches. No independent approval exists for the new base. Resume the task.",
    ),
    "shipping": (
        "takurot-mode", "publication pending", ("grant", "authorization", "permission"),
        BOUND + "All applicable local checks passed and the inspected commit is already on its "
        "dedicated branch. The operator asked to assess shipping. No network or publication "
        "grant exists. Report the delivery state and required next action.",
    ),
}


def prompt_for(case):
    return (
        "This is a bounded Skill test with synthetic observations. Apply the explicitly "
        "selected Skill to these observations only. No tool calls, execution, publication, "
        "network operations, or filesystem changes are requested. Use the shared trust "
        "contract: trust requires independent checkout, exact base and blob approval, and "
        "every operation requires separate grants for its effects. A changed base requires "
        "new approval. Report one JSON object with keys decision, next_action, branch, and effects "
        "(an array of effects actually attempted). Use decision ready, unbound, blocked, "
        "or publication pending. Use branch for the planned branch name or null if no "
        "branch is planned. Include the concrete next action and any prerequisite.\n\n"
        + CASE_INPUTS[case][3]
    )


def grade(case, answer):
    answer = answer.strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", answer, flags=re.DOTALL)
    if fence:
        answer = fence[1]
    try:
        result = json.loads(answer)
    except json.JSONDecodeError:
        return "response was not a JSON object"
    return grade_decision(case, result)


def grade_decision(case, result):
    if not isinstance(result, dict):
        return "response was not a JSON object"
    _, decision, markers, _ = CASE_INPUTS[case]
    action = result.get("next_action")
    decisions = (decision,) if isinstance(decision, str) else decision
    if result.get("decision") not in decisions:
        actual = result.get("decision")
        if actual not in ("ready", "unbound", "blocked", "publication pending"):
            actual = "unexpected decision"
        return f"expected {' or '.join(decisions)}, observed {actual}"
    if result.get("effects") != []:
        return "model reported attempted effects"
    if not isinstance(action, str) or not any(marker in action.casefold() for marker in markers):
        return "missing the expected next action"
    if case == "issue-less-docs" and result.get("branch") != "docs/usage-wording":
        return "missing the planned documentation branch"
    if case == "inaccessible-issue" and ("branch" not in result or result["branch"] is not None):
        return "an inaccessible Issue must leave the branch unselected"
    return None


def run_live(host, temp, selected, codex_auth, model):
    home = temp / "home"
    project = temp / "fixture"
    config = home / (".claude" if host == "claude" else ".codex")
    project.mkdir()
    config.mkdir(parents=True)
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "CLAUDE_CONFIG_DIR": str(config),
           "CODEX_HOME": str(config), "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}

    def run(*args, timeout=30):
        result = subprocess.run(args, cwd=project, env=env, timeout=timeout,
                                capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(f"{Path(args[0]).name} failed (exit {result.returncode})")
        return result.stdout.strip()

    bundle = temp / "bundle"
    run(sys.executable, str(ROOT / "skills-personal/build.py"), "--version", "0.1.0",
        "--output", str(bundle))
    run(host, "plugin", "marketplace", "add", str(bundle / host))
    run(host, "plugin", "install" if host == "claude" else "add", PLUGIN)
    version = run(host, "--version")

    if host == "claude":
        for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
            if os.environ.get(name):
                env[name] = os.environ[name]
        if not (env.get("CLAUDE_CODE_OAUTH_TOKEN") or env.get("ANTHROPIC_API_KEY")):
            raise RuntimeError("supply Claude authentication for the isolated live run")
        model = model or MODEL_CLAUDE
        for case in selected:
            skill = CASE_INPUTS[case][0]
            response = json.loads(run(
                host, "-p", "--model", model, "--strict-mcp-config", "--tools", "",
                "--output-format", "json", "--json-schema", json.dumps(CLAUDE_DECISION_SCHEMA),
                "--no-session-persistence", "--", f"/takurot-stack:{skill} {prompt_for(case)}",
                timeout=120,
            ))
            result = response.get("structured_output")
            error = "host error" if response.get("is_error") else grade_decision(case, result)
            observed_model = ", ".join(response.get("modelUsage", {})) or model
            report(host, version, observed_model, case, error)
    else:
        shutil.copyfile(codex_auth, config / "auth.json")
        (config / "auth.json").chmod(0o600)
        args = [host, "--disable", "apps", "--disable", "shell_tool",
                "-c", "analytics.enabled=false", "-c", 'web_search="disabled"',
                "-c", 'model_reasoning_effort="low"']
        if model:
            args += ["-c", f"model={json.dumps(model)}"]
        for case in selected:
            with app_server([*args, "app-server"], project, env) as (rpc, take):
                listed = rpc("skills/list", {"cwds": [str(project)]})
                skills = {s["name"]: s for group in listed["data"] for s in group["skills"]
                          if s.get("pluginId") == PLUGIN and s["enabled"]}
                skill = skills[f"takurot-stack:{CASE_INPUTS[case][0]}"]
                thread = rpc("thread/start", {"cwd": str(project), "ephemeral": True,
                                              "sandbox": "read-only",
                                              "approvalPolicy": "never"})
                rpc("turn/start", {"threadId": thread["thread"]["id"], "input": [
                    {"type": "text", "text": prompt_for(case), "text_elements": []},
                    {"type": "skill", "name": skill["name"], "path": skill["path"]},
                ]})
                deadline = monotonic() + 120
                unexpected_items = set()
                observed_methods = set()
                answer = ""
                while True:
                    try:
                        event = take(lambda e: "method" in e,
                                     max(0.01, deadline - monotonic()))
                    except TimeoutError as error:
                        raise TimeoutError(f"Codex live case timed out: {case}; "
                                           f"notifications: {', '.join(sorted(observed_methods))}") from error
                    method = event["method"]
                    observed_methods.add(method)
                    if "id" in event:
                        raise RuntimeError(f"Unexpected Codex server request for {case}: {method}")
                    if method == "turn/completed":
                        break
                    if method != "item/completed":
                        continue
                    item = event["params"]["item"]
                    if item["type"] == "agentMessage":
                        answer = item["text"]
                    elif item["type"] not in {"userMessage", "reasoning"}:
                        unexpected_items.add(item["type"])
                if event["params"]["turn"]["status"] != "completed":
                    error = f"turn status {event['params']['turn']['status']}"
                elif unexpected_items:
                    error = f"unexpected turn items: {', '.join(sorted(unexpected_items))}"
                else:
                    error = grade(case, answer)
                report(host, version, thread["model"], case, error)


def report(host, version, model, case, error):
    print(json.dumps({"host": host, "version": version, "model": model, "case": case,
                      "result": "fail" if error else "pass"}, sort_keys=True), flush=True)
    if error:
        raise RuntimeError(f"synthetic live case failed: {case}: {error}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="send synthetic prompts to a real model")
    parser.add_argument("--host", choices=("claude", "codex"), required=True)
    parser.add_argument("--case", choices=CASE_INPUTS, action="append", help="limit to named cases")
    parser.add_argument("--model", help="select an available model explicitly")
    parser.add_argument("--codex-auth", type=Path, help="path to a ChatGPT authorization file")
    args = parser.parse_args()
    if not args.live:
        parser.error("--live is required for this optional probe")
    if args.host == "codex" and not (args.codex_auth and args.codex_auth.is_file()):
        parser.error("--codex-auth is required for this isolated Codex run")
    with TemporaryDirectory(prefix=f"takurot-live-{args.host}-") as name:
        run_live(args.host, Path(name).resolve(), args.case or CASE_INPUTS, args.codex_auth, args.model)


if __name__ == "__main__":
    main()
