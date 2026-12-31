"""Verify the staged Noodle package using an isolated Codex and loopback provider."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.takurot_host_probe import app_server, codex_fixture_args, expect, loopback


PLUGIN = "noodle@poteto-skills"
SKILL = "noodle:noodle"
PROMPT = "What actions are available for the noodle:noodle skill in my current project?"
CONTENT = "Reuse the same ID when retrying registration."


def probe(marketplace: Path, codex: Path) -> dict[str, str]:
    with TemporaryDirectory(prefix="poteto-noodle-host-") as directory:
        root = Path(directory).resolve()
        project = root / "project"
        project.mkdir()
        home = root / "home"
        codex_home = home / ".codex"
        codex_home.mkdir(parents=True)
        env = {
            "HOME": str(home),
            "CODEX_HOME": str(codex_home),
            "PATH": f"{codex.parent}:/usr/bin:/bin",
            "GIT_CONFIG_NOSYSTEM": "1",
        }

        def run(*args: str | Path) -> str:
            return subprocess.run(
                args, cwd=project, env=env, text=True, capture_output=True, check=True, timeout=30,
            ).stdout

        run("git", "init", "-b", "main", "-q")
        run(codex, "plugin", "marketplace", "add", marketplace)
        installed = json.loads(run(codex, "plugin", "add", PLUGIN, "--json"))

        def record(body: object, requests: list[bool]) -> None:
            requests.append(CONTENT in json.dumps(body))

        with loopback(record) as (url, requests):
            port = url.rsplit(":", 1)[1]
            policy = (
                f'(version 1)(allow default)(deny network*)'
                f'(allow network-outbound (remote ip "localhost:{port}"))'
            )
            _, *args = codex_fixture_args(url)
            command = ["/usr/bin/sandbox-exec", "-p", policy, str(codex), *args]
            with app_server(command, project, env) as (rpc, take):
                groups = rpc("skills/list", {"cwds": [str(project)]})["data"]
                skills = [
                    skill for group in groups for skill in group["skills"]
                    if skill.get("pluginId") == PLUGIN and skill["enabled"]
                ]
                expect([skill["name"] for skill in skills] == [SKILL], "wrong Noodle skill inventory")
                skill = skills[0]
                path = Path(skill["path"]).resolve()
                expect(path.is_relative_to(codex_home), "Noodle skill is outside the isolated cache")
                plugin = path.parents[2]
                for name in ("schedule", "execute", "todo"):
                    expect((plugin / "templates" / name / "SKILL.md").is_file(), f"missing {name} template")
                helper = plugin / "scripts/noodle_project.py"
                status = json.loads(run(sys.executable, "-B", helper, "--project", project, "status"))
                expect(not status["initialized"], "installed status helper changed the fixture")

                for selected in (False, True):
                    thread = rpc("thread/start", {
                        "cwd": str(project), "ephemeral": True, "approvalPolicy": "never",
                    })
                    inputs = [{"type": "text", "text": PROMPT, "text_elements": []}]
                    if selected:
                        inputs.append({"type": "skill", "name": skill["name"], "path": skill["path"]})
                    rpc("turn/start", {"threadId": thread["thread"]["id"], "input": inputs})
                    event = take(lambda value: value.get("method") == "turn/completed")
                    expect(event["params"]["turn"]["status"] == "completed", "loopback turn failed")
            expect(requests == [False, True], "Noodle skill must load only for explicit selection")

        return {
            "codex": run(codex, "--version").strip(),
            "plugin": installed["version"],
            "skill": SKILL,
            "templates": "resolved",
            "status_helper": "resolved",
            "selection": "explicit only, verified against loopback requests",
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("marketplace", type=Path)
    args = parser.parse_args()
    binary = shutil.which("codex")
    if binary is None:
        parser.error("Codex executable is not available")
    print(json.dumps(probe(args.marketplace.resolve(), Path(binary).resolve()), sort_keys=True))


if __name__ == "__main__":
    main()
