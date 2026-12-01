#!/usr/bin/env python3
"""Probe native Skill loading through a loopback API and disposable host homes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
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
def loopback():
    requests = []

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.startswith("/v1/messages") and "count_tokens" not in self.path:
                record_probe(body, requests)
                events = anthropic_events()
            elif self.path == "/v1/responses":
                record_probe(body, requests)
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
        anchors = {**ANCHORS, "poteto-mode": "## Non-negotiables"}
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
def app_server(args, cwd, env):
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
        codex_args = ["codex", "-c", "analytics.enabled=false", "app-server",
                      "-c", f'model="{MODEL_CODEX}"', "-c", 'model_provider="fixture"',
                      "-c", 'model_providers.fixture.name="fixture"',
                      "-c", f'model_providers.fixture.base_url="{url}/v1"',
                      "-c", 'model_providers.fixture.wire_api="responses"']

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
                with app_server(codex_args, project, env) as (rpc, take):
                    listed = rpc("skills/list", {"cwds": [str(project)]})
                    entries = [skill for group in listed["data"] for skill in group["skills"]]
                    skills = {s["name"].split(":", 1)[1]: s for s in entries
                              if s.get("pluginId") == PLUGIN and s["enabled"]}
                    expect(any(s.get("pluginId") == "pstack@poteto-skills" and s["enabled"]
                               for s in entries), "Codex pstack plugin unavailable")
                    expect(set(skills) == (set(ANCHORS) if available else set()),
                           "Codex Skill inventory mismatch")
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=("claude", "codex"), required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix=f"takurot-{args.host}-") as name:
        directory = Path(name).resolve()
        bundles = {version: directory / version for version in ("0.1.0", "0.1.1")}
        for version, output in bundles.items():
            subprocess.run([sys.executable, str(ROOT / "skills-personal/build.py"),
                            "--version", version, "--output", str(output)], check=True, timeout=20)
        print(json.dumps(probe(args.host, directory, bundles), sort_keys=True))


if __name__ == "__main__":
    main()
