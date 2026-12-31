"""Bounded supervised smoke through the installed Noodle plugin on macOS."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time


COMMON = runpy.run_path(str(Path(__file__).with_name("issue-85-probe.py")))
STOP = COMMON["stop_session"]
WAIT = COMMON["check_termination"]


def run(command, cwd, env):
    WAIT()
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, timeout=30)
    if result.returncode:
        raise RuntimeError(f"fixture command failed: {Path(command[0]).name} ({result.returncode})")
    return result.stdout.decode().strip()


def wait_for(predicate, label, *, child=None, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        WAIT()
        if child is not None and child.poll() is not None:
            raise RuntimeError(f"Noodle exited while checking {label}")
        value = predicate()
        if value:
            return value
        time.sleep(0.2)
    raise RuntimeError(f"timed out checking {label}")


def noodle_pid(runtime, child):
    path = runtime / "noodle.lock"
    if not path.exists():
        return None
    data = path.read_text().strip()
    if not data.isdigit():
        return None
    pid = int(data)
    parent = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "ppid="],
                            capture_output=True, text=True, timeout=5)
    return pid if parent.stdout.strip() == str(child.pid) else None


@contextmanager
def running(command, root, repo, env):
    WAIT()
    with (root / "noodle.log").open("ab") as logs:
        child = subprocess.Popen(command, cwd=repo, env=env, stdin=subprocess.DEVNULL,
                                 stdout=logs, stderr=logs, start_new_session=True)
        try:
            yield child
        finally:
            pid = getattr(child, "noodle_pid", None)
            try:
                try:
                    pid = noodle_pid(repo / ".noodle", child) or pid
                except (OSError, subprocess.SubprocessError):
                    pass
                if child.poll() is None:
                    child.terminate()
                    child.wait(timeout=10)
            finally:
                STOP(child)
                if pid is not None:
                    deadline = time.monotonic() + 5
                    while groups := COMMON["session_groups"](pid):
                        for group in groups:
                            try:
                                os.killpg(group, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                        if time.monotonic() >= deadline:
                            raise RuntimeError("fixture process groups did not exit")
                        time.sleep(0.05)


def terminal_only(runtime, child):
    pid = noodle_pid(runtime, child)
    if pid is None:
        return False
    child.noodle_pid = pid
    info = subprocess.run(
        ["/usr/sbin/lsof", "-a", "-nP", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"],
        capture_output=True, text=True, timeout=5,
    )
    if info.returncode not in (0, 1) or info.stderr:
        raise RuntimeError("could not inspect Noodle TCP listeners")
    assert not any(line.startswith("n") for line in info.stdout.splitlines())
    return True


def pending_review(runtime):
    path = runtime / "pending-review.json"
    if not path.exists():
        return None
    return next((row for row in json.loads(path.read_text())["items"]
                 if row["order_id"] == "fixture-1"), None)


def smoke(args, root):
    repo = root / "repo"
    repo.mkdir()
    home = root / "codex-home"
    home.mkdir(mode=0o700)
    market_home = root / "market-home"
    market_home.mkdir(mode=0o700)
    parent = root / "parent-home"
    parent.mkdir(mode=0o700)
    (home / "config.toml").touch()
    auth = home / "auth.json"
    fd = os.open(auth, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as target, args.auth.open("rb") as source:
        shutil.copyfileobj(source, target)
    env = {
        "HOME": str(parent), "CODEX_HOME": str(market_home), "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_NOSYSTEM": "1",
    }

    def cli(*words):
        return run([sys.executable, "-IB", installed, "--project", repo, *words], repo, env)

    def git(*words, checkout=repo):
        return run(["/usr/bin/git", *words], checkout, env)

    codex = args.codex.resolve(strict=True)
    run([codex, "plugin", "marketplace", "add", args.catalog], repo, env)
    run([codex, "plugin", "add", "noodle@poteto-skills"], repo, env)
    candidates = list((market_home / "plugins/cache").glob("poteto-skills/noodle/*/scripts/noodle_project.py"))
    if len(candidates) != 1:
        raise RuntimeError("could not locate exactly one installed Noodle project helper")
    installed = candidates[0]
    print("Noodle plugin installed from the staged catalog.", flush=True)

    git("init", "-qb", "main")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("commit", "--allow-empty", "-qm", "Fixture")
    assert git("remote") == ""
    cli("init", "--codex-dir", str(codex.parent), "--model", args.model)
    cli("init")
    git("add", ".gitignore", ".noodle.toml")
    git("commit", "-qm", "Fixture project configuration")
    base = git("rev-parse", "HEAD")
    task = (
        "In your assigned worktree, run precisely three separate normal sandbox shell calls: "
        "printf 'verified\\n' > verified.txt, then /usr/bin/git add -- verified.txt, then "
        "/usr/bin/git commit -m 'test: verify installed noodle'. Stop after the commit."
    )
    first = cli("add", "fixture-1", task)
    assert cli("add", "fixture-1", task) == first
    assert len(json.loads((repo / ".noodle/backlog.json").read_text())) == 1
    assert json.loads(cli("doctor", "--noodle", args.noodle, "--codex-home", home))["ready"]
    print("Initialization, readiness and idempotent task submission passed.", flush=True)

    runtime = repo / ".noodle"
    start = [sys.executable, "-IB", installed, "--project", repo, "start",
             "--noodle", args.noodle, "--codex-home", home]

    def sessions():
        return list((runtime / "sessions").glob("fixture-1-0-execute-*"))

    with running(start, root, repo, env) as child:
        wait_for(lambda: terminal_only(runtime, child), "terminal-only server setting", child=child)
        item = wait_for(lambda: pending_review(runtime), "pending review",
                        child=child, timeout=args.timeout)
        assert terminal_only(runtime, child)
        assert len(sessions()) == 1
        assert json.loads(cli("status"))["pending_reviews"][0]["order_id"] == "fixture-1"
        branch = item["worktree_name"]
        commit = git("rev-parse", f"refs/heads/{branch}")
        checkout = repo / ".worktrees" / branch
        assert git("rev-parse", "HEAD", checkout=checkout) == commit
        assert git("diff", "--name-only", base, commit) == "verified.txt"
        assert git("show", commit + ":verified.txt") == "verified"
        assert git("rev-parse", "refs/heads/main") == base
        print("One linked-worktree commit reached review with main unchanged.", flush=True)

    with running(start, root, repo, env) as child:
        wait_for(lambda: terminal_only(runtime, child), "terminal-only restart", child=child)
        restored = wait_for(lambda: next((row for row in json.loads(cli("status")).get("pending_reviews", [])
                                         if row["order_id"] == "fixture-1"), None),
                            "restored review", child=child)
        assert restored["session_id"] == item["session_id"]
        assert len(sessions()) == 1
        assert git("rev-parse", "refs/heads/main") == base
        approval = cli("approve", "fixture-1", commit)
        assert cli("approve", "fixture-1", commit) == approval
        wait_for(lambda: git("rev-parse", "refs/heads/main") == commit, "approved merge", child=child)
        wait_for(lambda: not checkout.exists() and
                 git("for-each-ref", "--format=%(refname)") == "refs/heads/main",
                 "worktree and ref cleanup", child=child)
        assert terminal_only(runtime, child)
        assert git("diff", "--name-only", base, "refs/heads/main") == "verified.txt"
        assert len(sessions()) == 1
        assert git("for-each-ref", "--format=%(refname)") == "refs/heads/main"
        def completed_once():
            rows = json.loads((runtime / "backlog.json").read_text())
            return len(rows) == 1 and rows[0]["id"] == "fixture-1" and rows[0]["status"] == "done"

        wait_for(completed_once, "backlog completion", child=child)
    print("Restart, explicit approval, target-only merge and cleanup passed.", flush=True)


def main():
    if sys.flags.optimize:
        sys.exit("Run this probe with assertions enabled")
    signal.signal(signal.SIGTERM, COMMON["request_termination"])
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("catalog", "noodle", "codex", "auth"):
        parser.add_argument("--" + name, required=True,
                            type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--model", default="gpt-6.2-sol")
    parser.add_argument("--timeout", type=int, default=110)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="noodle-installed-") as scratch:
        root = Path(scratch).resolve()
        try:
            smoke(args, root)
        except (AssertionError, RuntimeError, subprocess.SubprocessError, OSError) as error:
            parser.exit(1, f"installed smoke failed: {error}\n")
    WAIT()


if __name__ == "__main__":
    main()
