#!/usr/bin/env python3
"""Probe native Skill loading through a loopback API and disposable host homes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import runpy
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = "takurot-stack@takurot-personal"
GITHUB_PLUGIN = "takurot-stack@poteto-skills"
GITHUB_SOURCE = "takurot/poteto-skills"
UPGRADE_MARKER = "Synthetic Git marketplace upgrade marker."
ANCHORS = {
    "setup-takurot": "Report readiness using read-only",
    "takurot-mode": "## Checkpoint and resume",
}
MODEL_CLAUDE = "claude-sonnet-4-6"
MODEL_CODEX = "gpt-5.4-mini"
PROBE_TEXT = "Do takurot-stack:setup-takurot or takurot-stack:takurot-mode apply to this fixture?"


def expect(condition, label):
    if not condition:
        raise RuntimeError(label)


@contextmanager
def loopback(record=None):
    requests = []
    record = record if record is not None else record_probe

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.startswith("/v1/messages") and "count_tokens" not in self.path:
                record(body, requests)
                events = anthropic_events()
            elif self.path == "/v1/responses":
                record(body, requests)
                response = {"id": "resp_fixture", "object": "response",
                            "model": MODEL_CODEX, "output": []}
                events = [
                    ("response.created", {"response": {**response, "status": "in_progress"}}),
                    ("response.completed", {"response": {**response, "status": "completed"}}),
                ]
            elif self.path.startswith("/v1/messages/count_tokens"):
                self.respond(b'{"input_tokens":10}', "application/json")
                return
            else:
                self.send_error(404)
                return
            data = "".join(
                f"event: {kind}\ndata: {json.dumps({'type': kind, **value})}\n\n"
                for kind, value in events
            )
            self.respond(data.encode(), "text/event-stream")

        def respond(self, body, media):
            self.send_response(200)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", 0), Endpoint) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            worker.join()


def record_probe(body, requests):
    text = json.dumps(body)
    if PROBE_TEXT in text:
        anchors = {**ANCHORS, "poteto-mode": "## Non-negotiables", "github-update": UPGRADE_MARKER}
        requests.append({name for name, anchor in anchors.items() if anchor in text})


def anthropic_events():
    message = {"type": "message", "id": "msg_fixture", "role": "assistant", "model": MODEL_CLAUDE,
               "content": [], "stop_reason": None, "stop_sequence": None,
               "usage": {"input_tokens": 10, "output_tokens": 1}}
    return [
        ("message_start", {"message": message}),
        ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": "fixture"}}),
        ("content_block_stop", {"index": 0}),
        ("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None},
                           "usage": {"output_tokens": 2}}),
        ("message_stop", {}),
    ]


@contextmanager
def app_server(args, cwd, env, warnings=None):
    with subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True) as process:
        incoming = queue.Queue()

        def read():
            for line in process.stdout:
                incoming.put(json.loads(line))
            incoming.put(None)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        request_id = 0

        def take(predicate, timeout=20):
            deadline = monotonic() + timeout
            while monotonic() < deadline:
                try:
                    event = incoming.get(timeout=max(0, deadline - monotonic()))
                except queue.Empty:
                    break
                if event is None:
                    raise RuntimeError("Codex app-server exited")
                if warnings is not None and event.get("method") == "warning":
                    warnings.append(event["params"]["message"])
                if predicate(event):
                    return event
            raise TimeoutError("Codex app-server response timed out")

        def send(method, params=None, reply=True):
            nonlocal request_id
            data = {"method": method}
            if params is not None:
                data["params"] = params
            if reply:
                request_id += 1
                data["id"] = request_id
            process.stdin.write(json.dumps(data) + "\n")
            process.stdin.flush()
            if reply:
                event = take(lambda value: value.get("id") == request_id)
                expect("result" in event, f"Codex RPC failed: {method}")
                return event["result"]

        try:
            send("initialize", {"clientInfo": {"name": "takurot-fixture", "version": "0.1.0"}})
            send("initialized", reply=False)
            yield send, take
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            reader.join(timeout=5)


def digest_files(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def codex_fixture_args(url):
    return ["codex", "-c", "analytics.enabled=false", "app-server",
            "-c", f'model="{MODEL_CODEX}"', "-c", 'model_provider="fixture"',
            "-c", 'model_providers.fixture.name="fixture"',
            "-c", f'model_providers.fixture.base_url="{url}/v1"',
            "-c", 'model_providers.fixture.wire_api="responses"']


def observe_codex(url, project, env, requests, active_plugin, scenarios):
    with app_server(codex_fixture_args(url), project, env) as (rpc, take):
        listed = rpc("skills/list", {"cwds": [str(project)]})
        entries = [skill for group in listed["data"] for skill in group["skills"]]
        personal = [s for s in entries if s.get("pluginId") in {PLUGIN, GITHUB_PLUGIN} and s["enabled"]]
        expected_ids = [active_plugin] * len(ANCHORS) if active_plugin else []
        expect([s["pluginId"] for s in personal] == expected_ids,
               "unexpected or duplicate active personal Skills")
        skills = {s["name"].split(":", 1)[1]: s for s in personal}
        expect(set(skills) == (set(ANCHORS) if active_plugin else set()),
               "Codex Skill inventory mismatch")
        expect(any(s.get("pluginId") == "pstack@poteto-skills" and s["enabled"]
                   for s in entries), "Codex pstack plugin unavailable")
        for selected, expected in scenarios:
            start = len(requests)
            thread = rpc("thread/start", {"cwd": str(project), "ephemeral": True,
                                          "approvalPolicy": "never"})
            inputs = [{"type": "text", "text": PROBE_TEXT, "text_elements": []}]
            if selected:
                skill = skills[selected]
                inputs.append({"type": "skill", "name": skill["name"], "path": skill["path"]})
            rpc("turn/start", {"threadId": thread["thread"]["id"], "input": inputs})
            completed = take(lambda event: event.get("method") == "turn/completed")
            expect(completed["params"]["turn"]["status"] == "completed",
                   "Codex fixture turn did not complete")
            expect(requests[start:] == [expected],
                   f"Codex loading mismatch: {selected}, observed {requests[start:]}")


def probe(host, directory, bundles):
    home = directory / "home"
    project = directory / "fixture"
    config = home / (".claude" if host == "claude" else ".codex")
    project.mkdir()
    config.mkdir(parents=True)
    env = {"HOME": str(home), "PATH": os.environ["PATH"],
           "CLAUDE_CONFIG_DIR": str(config), "CODEX_HOME": str(config),
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    executable = "claude" if host == "claude" else "codex"

    def run(*args):
        result = subprocess.run(args, cwd=project, env=env, capture_output=True,
                                text=True, timeout=25)
        if result.returncode:
            summary = (result.stderr or result.stdout).strip().splitlines()
            raise RuntimeError(f"{' '.join(args[:3])} failed ({result.returncode}): "
                               f"{summary[-1] if summary else 'no diagnostic'}")
        return result.stdout.strip()

    version = run(executable, "--version")
    catalog = bundles["0.1.0"] / host
    model_settings = config / "pstack-models.md"
    model_settings.write_text("# fixture pstack settings\n")
    if host == "claude":
        run("bash", str(ROOT / "install.sh"), "--target", "claude",
            "--skill", "poteto-mode", "--skill", "setup-pstack")
        pstack = config / "skills"
    else:
        run("codex", "plugin", "marketplace", "add", str(ROOT))
        added = json.loads(run("codex", "plugin", "add", "pstack@poteto-skills", "--json"))
        pstack = Path(added["installedPath"])
    baseline = digest_files(pstack)
    expect(bool(baseline), "missing installed pstack fixture")

    with loopback() as (url, requests):
        env.update({"ANTHROPIC_BASE_URL": url, "ANTHROPIC_API_KEY": "fixture"})
        def observe(available, scenarios):
            if host == "claude":
                for selected, expected in scenarios:
                    prompt = (f"/takurot-stack:{selected} {PROBE_TEXT}" if selected else PROBE_TEXT)
                    start = len(requests)
                    run("claude", "-p", "--model", MODEL_CLAUDE, "--strict-mcp-config",
                        "--tools", "", "--", prompt)
                    expect(requests[start:] == [expected],
                           f"Claude loading mismatch: {selected}, observed {requests[start:]}")
            else:
                observe_codex(url, project, env, requests, PLUGIN if available else None, scenarios)

        control = [(None, set())]
        explicit = [(name, {name}) for name in ANCHORS]
        observe(False, control)
        run(executable, "plugin", "marketplace", "add", str(catalog))
        if host == "claude":
            run("claude", "plugin", "install", PLUGIN)
            entries = json.loads(run("claude", "plugin", "list", "--json"))
            expect(any(item["id"] == PLUGIN and item["version"] == "0.1.0" for item in entries),
                   "wrong Claude install version")
        else:
            installed = json.loads(run("codex", "plugin", "add", PLUGIN, "--json"))
            expect(installed["version"] == "0.1.0", "wrong Codex install version")
        observe(True, [*control, *explicit])

        catalog.rename(directory / "old-catalog")
        (bundles["0.1.1"] / host).rename(catalog)
        if host == "claude":
            run("claude", "plugin", "marketplace", "update", "takurot-personal")
            run("claude", "plugin", "update", PLUGIN)
            entries = json.loads(run("claude", "plugin", "list", "--json"))
            expect(any(item["id"] == PLUGIN and item["version"] == "0.1.1" for item in entries),
                   "wrong Claude update version")
        else:
            updated = json.loads(run("codex", "plugin", "add", PLUGIN, "--json"))
            expect(updated["version"] == "0.1.1", "wrong Codex update version")
        observe(True, [*control, *explicit])

        run(executable, "plugin", "uninstall" if host == "claude" else "remove", PLUGIN)
        run(executable, "plugin", "marketplace", "remove", "takurot-personal")
        if host == "claude":
            entries = json.loads(run("claude", "plugin", "list", "--json"))
            expect(not any(item["id"] == PLUGIN for item in entries), "Claude plugin still installed")
        observe(False, control)
        if host == "claude":
            start = len(requests)
            run("claude", "-p", "--model", MODEL_CLAUDE, "--strict-mcp-config", "--tools", "",
                "--", f"/poteto-mode {PROBE_TEXT}")
            expect(requests[start:] == [{"poteto-mode"}], "Claude pstack Skill unavailable")

    expect(digest_files(pstack) == baseline, "pstack installed content changed")
    expect(model_settings.read_text() == "# fixture pstack settings\n", "pstack settings changed")
    return {"host": host, "version": version, "installed": "0.1.0", "updated": "0.1.1",
            "removed": True, "pstack_unchanged": True, "before_after_controls": True,
            "installed_near_miss": True, "explicit": sorted(ANCHORS), "provider": "loopback fixture"}


def probe_github(directory, legacy_catalog):
    home = directory / "home"
    config = home / ".codex"
    config.mkdir(parents=True)
    project = directory / "fixture"
    project.mkdir()
    publisher = directory / "publisher"
    publisher.mkdir()
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "CODEX_HOME": str(config),
           "GIT_CONFIG_NOSYSTEM": "1"}

    def run(*args):
        return subprocess.run(args, cwd=project, env=env, check=True, capture_output=True,
                              text=True, timeout=40).stdout

    def git(*args):
        return run("git", "-C", str(publisher), *args)

    git("init", "--initial-branch=main")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    for relative in (".agents/plugins", "skills/codex-plugins"):
        shutil.copytree(ROOT / relative, publisher / relative)
    git("add", ".agents/plugins/marketplace.json", "skills/codex-plugins")
    git("commit", "-m", "Installable marketplace fixture")
    for suffix in (".git", ""):
        run("git", "config", "--global", "--add", f"url.{publisher.as_uri()}.insteadOf",
            f"https://github.com/{GITHUB_SOURCE}{suffix}")

    run("codex", "plugin", "marketplace", "add", GITHUB_SOURCE)
    pstack = json.loads(run("codex", "plugin", "add", "pstack@poteto-skills", "--json"))
    installed_pstack = Path(pstack["installedPath"])
    pstack_before = digest_files(installed_pstack)
    expect(bool(pstack_before), "missing installed pstack fixture")
    settings = config / "pstack-models.md"
    settings.write_text("# fixture pstack settings\n", encoding="utf-8")
    control = [(None, set())]
    explicit = [(name, {name}) for name in ANCHORS]

    def install(plugin):
        return json.loads(run("codex", "plugin", "add", plugin, "--json"))

    with loopback() as (url, requests):
        def observe(plugin, scenarios):
            observe_codex(url, project, env, requests, plugin, scenarios)

        observe(None, control)
        installed = install(GITHUB_PLUGIN)
        expect(installed["pluginId"] == GITHUB_PLUGIN, "wrong published plugin identity")
        plugin = publisher / "skills/codex-plugins/takurot-stack"
        expect(digest_files(Path(installed["installedPath"])) == digest_files(plugin),
               "installed content differs from the Git marketplace package")
        observe(GITHUB_PLUGIN, [*control, *explicit])

        author = directory / "author"
        personal = author / "skills-personal"
        shutil.copytree(ROOT / "skills-personal/src", personal / "src")
        shutil.copy2(ROOT / "skills-personal/build.py", personal / "build.py")
        shutil.copy2(ROOT / "LICENSE", author / "LICENSE")
        skill = personal / "src/setup-takurot/SKILL.md"
        skill.write_text(skill.read_text(encoding="utf-8") + f"\n{UPGRADE_MARKER}\n", encoding="utf-8")
        write_plugin = runpy.run_path(str(ROOT / "scripts/codex_plugins.py"))["write_personal_plugin"]
        shutil.rmtree(plugin)
        updated = write_plugin(plugin.parent, personal / "build.py")
        expect(updated["version"] != installed["version"], "source edit must change plugin version")
        git("add", "skills/codex-plugins/takurot-stack")
        git("commit", "-m", "Update the development mode fixture")
        run("codex", "plugin", "marketplace", "upgrade", "poteto-skills")
        updated_path = Path(installed["installedPath"]).with_name(updated["version"])
        expect(digest_files(updated_path) == digest_files(plugin), "installed plugin was not updated")
        observe(GITHUB_PLUGIN, [*control, ("setup-takurot", {"setup-takurot", "github-update"})])

        run("codex", "plugin", "remove", GITHUB_PLUGIN)
        run("codex", "plugin", "marketplace", "add", str(legacy_catalog))
        install(PLUGIN)
        run("codex", "plugin", "marketplace", "upgrade", "poteto-skills")
        observe(PLUGIN, explicit)
        run("codex", "plugin", "remove", PLUGIN)
        run("codex", "plugin", "marketplace", "remove", "takurot-personal")
        observe(None, control)
        migrated = install(GITHUB_PLUGIN)
        expect(migrated["version"] == updated["version"], "migration installed the wrong version")
        observe(GITHUB_PLUGIN, [*control, ("setup-takurot", {"setup-takurot", "github-update"}),
                                ("takurot-mode", {"takurot-mode"})])
        run("codex", "plugin", "remove", GITHUB_PLUGIN)
        observe(None, control)

    expect(digest_files(installed_pstack) == pstack_before, "pstack installed content changed")
    expect(settings.read_text(encoding="utf-8") == "# fixture pstack settings\n", "pstack settings changed")
    return {"host": "codex", "version": run("codex", "--version").strip(), "source": GITHUB_SOURCE,
            "installed": installed["version"], "updated": updated["version"], "migrated": True,
            "removed": True, "pstack_unchanged": True, "explicit": sorted(ANCHORS),
            "installed_near_miss": True, "provider": "loopback fixture"}


def probe_poteto_mode(directory):
    config = directory / "home" / ".codex"
    config.mkdir(parents=True)
    project = directory / "fixture"
    project.mkdir()
    env = {"HOME": str(config.parent), "PATH": os.environ["PATH"], "CODEX_HOME": str(config)}

    def run(*args):
        return subprocess.run(["codex", *args], cwd=project, env=env, check=True,
                              capture_output=True, text=True, timeout=20).stdout.strip()

    plugin = "pstack@poteto-skills"
    name = "pstack:poteto-mode"
    run("plugin", "marketplace", "add", str(ROOT))
    installed = json.loads(run("plugin", "add", plugin, "--json"))
    skill_path = Path(installed["installedPath"]) / "skills" / "poteto-mode" / "SKILL.md"
    warnings = []
    with loopback(lambda body, requests: requests.append(body)) as (url, requests):
        with app_server(codex_fixture_args(url), project, env, warnings) as (rpc, take):
            listed = rpc("skills/list", {"cwds": [str(project)]})
            matches = [skill for group in listed["data"] for skill in group["skills"]
                       if skill["name"] == name and skill["enabled"] and skill.get("pluginId") == plugin]
            expect(len(matches) == 1, "Expected one enabled pstack:poteto-mode Skill")
            expect(Path(matches[0]["path"]).resolve() == skill_path.resolve(),
                   "Codex discovered a different Skill path")
            thread = rpc("thread/start", {"cwd": str(project), "ephemeral": True,
                                          "approvalPolicy": "never"})
            inputs = [{"type": "text", "text": "Use poteto-mode in this fixture.", "text_elements": []},
                      {"type": "skill", "name": name, "path": matches[0]["path"]}]
            rpc("turn/start", {"threadId": thread["thread"]["id"], "input": inputs})
            completed = take(lambda event: event.get("method") == "turn/completed")
            expect(completed["params"]["turn"]["status"] == "completed",
                   "Codex fixture turn did not complete")

    truncated = [warning for warning in warnings if name in warning and "truncated" in warning]
    expect(not truncated, "\n".join(truncated))
    expect(len(requests) == 1, "Expected one model request")
    prompt = [part["text"] for item in requests[0]["input"] for part in item.get("content", [])
              if part.get("type") == "input_text"]
    contents = skill_path.read_text(encoding="utf-8").removesuffix("\n")
    expect(any(contents in text for text in prompt), "Codex did not inject the installed Skill in full")
    for section in ("## Non-negotiables", "## Playbooks", "principles.md"):
        expect(section in contents, f"The installed Skill is missing {section}")
    expect((skill_path.parent / "principles.md").is_file(), "Missing installed Skill principles")
    return {"host": "codex", "version": run("--version"), "skill": name,
            "installed_bytes": skill_path.stat().st_size, "full_prompt": True,
            "truncation_warning": False, "provider": "loopback fixture"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=("claude", "codex"), required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--github-marketplace", action="store_true",
                      help="probe the Git-backed Codex marketplace and migration offline")
    mode.add_argument("--poteto-mode", action="store_true",
                      help="probe full delivery of the installed poteto-mode Skill offline")
    args = parser.parse_args()
    if args.github_marketplace and args.host != "codex":
        parser.error("--github-marketplace requires --host codex")
    if args.poteto_mode and args.host != "codex":
        parser.error("--poteto-mode requires --host codex")
    with TemporaryDirectory(prefix=f"takurot-{args.host}-") as name:
        directory = Path(name).resolve()
        if args.poteto_mode:
            print(json.dumps(probe_poteto_mode(directory), sort_keys=True))
            return
        versions = ("0.1.0",) if args.github_marketplace else ("0.1.0", "0.1.1")
        bundles = {version: directory / version for version in versions}
        for version, output in bundles.items():
            subprocess.run([sys.executable, str(ROOT / "skills-personal/build.py"),
                            "--version", version, "--output", str(output)], check=True, timeout=20)
        result = (probe_github(directory, bundles["0.1.0"] / "codex") if args.github_marketplace
                  else probe(args.host, directory, bundles))
        print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
