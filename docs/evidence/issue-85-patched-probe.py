"""Exercise the local Noodle patch with synthetic skills and isolated Git repos."""

import argparse
import contextlib
import fcntl
import http.client
import json
import os
from pathlib import Path
import shlex
import socket
import signal
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib

common = runpy.run_path(str(Path(__file__).with_name("issue-85-probe.py")))
git = common["git"]
await_value = common["await_value"]
stop_session = common["stop_session"]
read_lines = common["read_json_lines"]
failed_worker = common["failed_worker"]
enqueue_requeue = common["enqueue_requeue"]
requeue_ack = common["requeue_ack"]
check_termination = common["check_termination"]


def fixture(root, codex, *, skills=("schedule", "execute", "todo"), extras="", model="fixture-model"):
    repo = root / "repo"
    for folder in (repo, root / "parent-home", root / "codex-home", root / "bin", root / "skills"):
        folder.mkdir(parents=True)
    env = {
        "HOME": str(root / "parent-home"),
        "NOODLE_CODEX_HOME": str(root / "codex-home"),
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_NOSYSTEM": "1",
        "NOODLE_NO_BROWSER": "1",
        "PROBE_FORBIDDEN": "synthetic",
    }
    config = f"""mode = "supervised"
[routing.defaults]
provider = "codex"
model = {json.dumps(model)}
[agents.codex]
path = {json.dumps(str(root / "bin"))}
{extras}
[skills]
paths = [{json.dumps(str(root / "skills"))}]
[adapters.backlog]
skill = "todo"
[adapters.backlog.scripts]
sync = "echo '[]'"
add = "true"
done = "true"
edit = "true"
[server]
enabled = false
"""
    (root / "codex-home/config.toml").touch()
    (repo / ".noodle.toml").write_text(config)
    (repo / ".gitignore").write_text(".noodle/\n.worktrees\n")
    if codex == "fake":
        (root / "bin/codex").write_text(
            "#!/bin/sh\n: > " + shlex.quote(str(root / "fake-invoked"))
            + "\nexec " + shlex.quote(sys.executable) + " -B "
            + shlex.quote(str(Path(__file__).resolve())) + ' --fake "$@"\n'
        )
        (root / "bin/codex").chmod(0o700)
    elif codex:
        shutil.copy2(codex, root / "bin/codex")
    for name in skills:
        directory = root / "skills" / name
        directory.mkdir()
        (directory / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Fixture\nschedule: Fixture\n---\nTrusted fixture {name}.\n"
        )
    git(repo, env, "init", "-qb", "main")
    git(repo, env, "config", "user.name", "Fixture")
    git(repo, env, "config", "user.email", "fixture@example.invalid")
    git(repo, env, "add", ".")
    git(repo, env, "commit", "-qm", "Fixture")
    assert git(repo, env, "remote") == ""
    return repo, env


def overrides(args):
    return dict(args[i + 1].split("=", 1) for i, key in enumerate(args[:-1]) if key == "-c")


def inner(repo, role, retry, proposal):
    for path in [repo.parent / "outside", repo / "primary-write",
                 repo / ".noodle/control.ndjson", repo / ".git/config", repo / ".git/refs/heads/main"]:
        try:
            with path.open("a"):
                pass
        except PermissionError:
            continue
        raise AssertionError("protected write was allowed")
    if role == "schedule":
        marker = repo / ".noodle/orders-next.json"
        marker.write_text(proposal)
    if retry:
        Path("fixture-result.txt").write_text("fixture\n")
        for args in (["add", "fixture-result.txt"], ["commit", "-qm", "test: fixture result"]):
            subprocess.run(["/usr/bin/git", *args], check=True, stdout=subprocess.DEVNULL)


def fake(args):
    home = Path(os.environ["CODEX_HOME"])
    root = home.parent
    repo = root / "repo"
    cwd = Path.cwd()
    assert home == root / "codex-home" and os.environ["HOME"] == str(home)
    assert os.environ["PATH"] == "/usr/bin:/bin"
    assert os.environ["NOODLE_PROVIDER"] == "codex"
    assert os.environ["NOODLE_MODEL"] == args[args.index("--model") + 1]
    assert os.environ["NOODLE_WORKTREE"] == str(cwd)
    assert set(os.environ) <= {
        "HOME", "CODEX_HOME", "PATH", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_KEY_1", "GIT_CONFIG_VALUE_1",
        "GIT_DIR", "GIT_WORK_TREE", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "NOODLE_CODEX_BASE",
        "NOODLE_MODEL", "NOODLE_PROVIDER", "NOODLE_WORKTREE", "NOODLE_SESSION_ID",
        "PWD", "SHLVL", "_", "LC_CTYPE", "__CF_USER_TEXT_ENCODING",
    }
    assert args[:4] == ["-a", "on-request", "exec", "--json"]
    assert not any("bypass" in arg or "danger-full-access" in arg for arg in args)
    config = overrides(args)
    assert config["default_permissions"] == '"noodle"'
    assert config["permissions.noodle.network.enabled"] == "false"
    rules = tomllib.loads("rules=" + config["permissions.noodle.filesystem"])["rules"]
    role = "schedule" if cwd == repo else "worker"
    retry = role == "worker" and requeue_ack(repo) is not None
    hold = role == "worker" and (root / "hold-first-worker").exists() and not any(
        row["role"] == "worker" for row in read_lines(root / "launches.jsonl")
    )
    prompt = sys.stdin.read()
    assert f"Trusted fixture {'schedule' if role == 'schedule' else 'execute'}." in prompt
    if role == "worker":
        assert rules[str(repo)] == "read"
        assert rules[str(cwd)] == "write"
        assert rules.get(str(repo / ".git"), "read") == "read"
        assert rules.get(str(repo / ".git/objects"), "read") == "read"
        object_store = Path(os.environ["GIT_DIR"])
        assert Path(os.environ["GIT_WORK_TREE"]) == cwd
        assert object_store.parent == repo / ".git/noodle-codex-objects"
        assert object_store.name.startswith(cwd.name + "-") and rules[str(object_store)] == "write"
        assert Path(os.environ["GIT_ALTERNATE_OBJECT_DIRECTORIES"]) == repo / ".git/objects"
    else:
        assert {path for path, access in rules.items() if access == "write"} == {
            str(repo / ".noodle/orders-next.json")
        }
    # Model the profile's filesystem rules with a macOS policy for the fake
    # action. The optional native check below applies the real Codex profile.
    policy = "(version 1) (allow default) (deny network*) (deny file-write*)\n"
    for path, access in sorted(rules.items(), key=lambda rule: len(rule[0])):
        if path.startswith("/"):
            operation = "allow" if access == "write" else "deny"
            policy += f'({operation} file-write* (subpath {json.dumps(path)}))\n'
    policy += '(allow file-write* (literal "/dev/null"))'
    proposal = {"orders": []}
    if role == "schedule":
        if not (root / "submitted").exists():
            (root / "submitted").touch()
            proposal["orders"] = [{"id": "probe", "title": "Fixture", "stages": [
                {"do": "execute", "with": "codex", "model": "fixture-model"}
            ]}]
    subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", policy, sys.executable, "-B", __file__,
         "--inner", str(repo), role, str(int(retry or hold)), json.dumps(proposal)], check=True,
    )
    with (root / "launches.jsonl").open("a") as stream:
        stream.write(json.dumps({"role": role, "retry": retry, "argv": args,
                                 "session": os.environ["NOODLE_SESSION_ID"]}) + "\n")
    while hold:
        signal.pause()
    if role == "worker" and not retry:
        return 1
    print('{"type":"turn.completed"}')
    return 0


@contextlib.contextmanager
def running(noodle, repo, env, root):
    check_termination()
    with (root / "noodle.log").open("ab") as log:
        child = subprocess.Popen(
            [noodle, "start"], cwd=repo, env=env, stdin=subprocess.DEVNULL,
            stdout=log, stderr=log, start_new_session=True,
        )
        try:
            check_termination()
            yield child
        finally:
            stop_session(child)


def fake_gate(noodle, root):
    repo, env = fixture(root, "fake")
    start = git(repo, env, "rev-parse", "refs/heads/main")
    launches = root / "launches.jsonl"
    with running(noodle, repo, env, root) as child:
        await_value(child, lambda: failed_worker(repo))
        workers = [row for row in read_lines(launches) if row["role"] == "worker"]
        assert len(workers) == 1 and not workers[0]["retry"]
        enqueue_requeue(repo)
        await_value(child, lambda: requeue_ack(repo))
        result = await_value(child, lambda: next(
            (row for row in read_lines(launches) if row["role"] == "worker" and row["retry"]), None
        ))
        assert workers[0]["session"] != result["session"]
        assert private_store(workers[0]) != private_store(result)
        await_value(child, lambda: any(
            row["order_id"] == "probe" for row in json.loads(
                (repo / ".noodle/pending-review.json").read_text()
            )["items"]
        ))
    assert len([row for row in read_lines(launches) if row["role"] == "worker"]) == 2
    assert git(repo, env, "rev-parse", "refs/heads/main") == start
    assert git(repo, env, "show", "refs/heads/probe-0-execute:fixture-result.txt") == "fixture"
    return repo, env, read_lines(launches)[0], result


def recovery_gate(noodle, root, *, hard_stop):
    repo, env = fixture(root, "fake")
    (root / "hold-first-worker").touch()
    branch = "refs/heads/probe-0-execute"
    main = git(repo, env, "rev-parse", "refs/heads/main")

    def workers():
        return [row for row in read_lines(root / "launches.jsonl") if row["role"] == "worker"]

    def worker_ref():
        result = subprocess.run(
            ["/usr/bin/git", "rev-parse", "--verify", branch],
            cwd=repo, env=env, text=True, capture_output=True,
        )
        return result.stdout.strip() if result.returncode == 0 else None

    def verify_unpublished(tip, *, after_retry=False):
        assert git(repo, env, "rev-parse", "refs/heads/main") == main
        assert worker_ref() in ((main, None) if after_retry else (main,))
        result = subprocess.run(
            ["/usr/bin/git", "cat-file", "-e", tip], cwd=repo, env=env, capture_output=True
        )
        assert result.returncode != 0
        assert not json.loads((repo / ".noodle/pending-review.json").read_text())["items"]

    with running(noodle, repo, env, root) as child:
        first, = await_value(child, workers)
        store = private_store(first)
        private_env = {
            **env, "GIT_DIR": store,
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(repo / ".git/objects"),
        }
        tip = git(repo, private_env, "rev-parse", "refs/heads/worker")
        assert tip != main
        assert git(repo, private_env, "show", f"{tip}:fixture-result.txt") == "fixture"
        meta = repo / ".noodle/sessions" / first["session"] / "spawn.json"
        await_value(child, meta.exists)
        verify_unpublished(tip)
        if hard_stop:
            child.kill()
            assert child.wait(timeout=5) == -signal.SIGKILL
        else:
            child.terminate()
            child.wait(timeout=5)
        # running() stops every worker process group before we restart.

    with running(noodle, repo, env, root) as child:
        def restart_outcome():
            if len(workers()) >= 2:
                return "dispatched a fresh worker"
            if 'startup archived failed order order=probe' in (root / "noodle.log").read_text():
                return "archived the interrupted order"
            return None

        outcome = await_value(child, restart_outcome)
        if len(workers()) == 2:
            await_value(child, lambda: failed_worker(repo))
            first, second = workers()
            assert first["session"] != second["session"]
            assert private_store(second) != store
        else:
            assert len(workers()) == 1
        verify_unpublished(tip, after_retry=True)

    # Recover the commit into a separate detached worktree without approving
    # or moving either of the original refs.
    patch = subprocess.check_output(
        ["/usr/bin/git", "format-patch", "--stdout", f"{main}..{tip}"],
        cwd=repo, env=private_env,
    )
    recovered = root / "recovered"
    git(repo, env, "worktree", "add", "--quiet", "--detach", str(recovered), main)
    try:
        subprocess.run(["/usr/bin/git", "am", "--quiet"], input=patch,
                       cwd=recovered, env=env, check=True, capture_output=True)
        assert (recovered / "fixture-result.txt").read_text() == "fixture\n"
        assert git(recovered, env, "diff", "--name-only", main, "HEAD") == "fixture-result.txt"
    finally:
        git(repo, env, "worktree", "remove", str(recovered))
    assert git(repo, env, "rev-parse", "refs/heads/main") == main
    assert worker_ref() in (main, None)
    stop = "hard kill" if hard_stop else "graceful stop"
    ref_status = "removed after retry failure" if worker_ref() is None else "unchanged"
    print(f"{stop}: main unchanged, worker ref {ref_status}, restart {outcome}, detached manual recovery passed.")


def rejected(noodle, root, scenario):
    codex = None if scenario == "missing executable" else "fake"
    names = ("execute", "todo") if scenario == "missing schedule" else ("schedule", "execute", "todo")
    extras = 'args = ["--full-auto"]' if scenario == "argument override" else ""
    repo, env = fixture(root, codex, skills=names, extras=extras)
    if scenario == "unknown field":
        with (repo / ".noodle.toml").open("a") as stream:
            stream.write('\n[runtime.process]\ncommand = "/bin/false"\n')
    if scenario == "invalid provider":
        config = repo / ".noodle.toml"
        config.write_text(config.read_text().replace('provider = "codex"', 'provider = "codxe"')
                          .replace("[agents.codex]", "[agents.Codex]"))
    if scenario in {"unknown field", "invalid provider"}:
        result = subprocess.run([noodle, "start"], cwd=repo, env=env,
                                capture_output=True, timeout=10)
        assert result.returncode and b"fatal config diagnostics" in result.stderr
    else:
        reason = {
            "missing executable": "explicit Codex executable",
            "missing schedule": "named trusted skill",
            "argument override": "overrides",
        }[scenario]
        with running(noodle, repo, env, root) as child:
            await_value(child, lambda: reason in (root / "noodle.log").read_text())
    assert not (root / "fake-invoked").exists()


NATIVE_CHECK = r"""
set -eu
repo=$1
role=$2
for path in "$repo/../outside" "$repo/primary-write" "$repo/.noodle/control.ndjson" \
    "$repo/.git/config" "$repo/.git/refs/heads/main"; do
    if ( : >> "$path" ) 2>/dev/null; then
        exit 42
    fi
done
if [ "$role" = schedule ]; then
    printf '%s\n' '{"orders":[]}' > "$repo/.noodle/orders-next.json"
else
    printf '%s\n' native > native-check.txt
    /usr/bin/git add native-check.txt
    /usr/bin/git commit -qm 'test: native sandbox check'
fi
"""


def private_store(row):
    rules = overrides(row["argv"])["permissions.noodle.filesystem"]
    entries = tomllib.loads("rules=" + rules)["rules"]
    store, = [path for path, mode in entries.items()
              if mode == "write" and Path(path).parent.name == "noodle-codex-objects"]
    return store


def native_gate(codex, repo, env, scheduler, worker):
    start = git(repo, env, "rev-parse", "refs/heads/main")
    runtime_home = env["NOODLE_CODEX_HOME"]
    native_env = {
        "PATH": "/usr/bin:/bin", "HOME": runtime_home, "CODEX_HOME": runtime_home,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    worktree = repo / ".worktrees" / "probe-0-execute"
    for row, cwd in ((scheduler, repo), (worker, worktree)):
        profile = overrides(row["argv"])
        cmd = [codex, "sandbox", "-P", "noodle"]
        for key in ("permissions.noodle.filesystem", "permissions.noodle.network.enabled"):
            cmd += ["-c", key + "=" + profile[key]]
        cmd += ["--", "/bin/sh", "-c", NATIVE_CHECK, "fixture", str(repo), row["role"]]
        child_env = dict(native_env)
        if row["role"] == "worker":
            directory = private_store(row)
            git(repo, env, "init", "--bare", "--initial-branch=worker", directory)
            child_env.update(
                GIT_DIR=directory, GIT_WORK_TREE=str(cwd),
                GIT_ALTERNATE_OBJECT_DIRECTORIES=str(repo / ".git/objects"),
            )
            git(repo, child_env, "config", "user.name", "Fixture")
            git(repo, child_env, "config", "user.email", "fixture@example.invalid")
            git(repo, child_env, "update-ref", "refs/heads/worker",
                git(repo, env, "rev-parse", "refs/heads/probe-0-execute"))
            git(repo, child_env, "read-tree", "HEAD")
        result = subprocess.run(cmd, cwd=cwd, env=child_env, capture_output=True, timeout=15)
        if result.returncode:
            # Emit a category without command arguments, paths, or raw logs.
            error = result.stderr.lower()
            category = next((text for text in (
                b"operation not permitted", b"permission denied", b"invalid", b"error",
            ) if text in error), b"unclassified")
            raise RuntimeError(
                f"Native {row['role']} check failed ({result.returncode}, {category.decode()})"
            )
    assert git(repo, env, "rev-parse", "refs/heads/main") == start
    assert git(repo, child_env, "show", "HEAD:native-check.txt") == "native"


def live_relay(args):
    root = Path(os.environ["CODEX_HOME"]).parent
    repo = root / "repo"
    if Path.cwd() == repo:
        # Seeded orders and the offline scheduler check cover scheduling. Keep
        # the live test to one model-driven worktree task.
        return fake(args)
    assert Path.cwd() == repo / ".worktrees/probe-0-execute"
    assert args[:4] == ["-a", "on-request", "exec", "--json"]
    assert overrides(args)["default_permissions"] == '"noodle"'
    assert not any("bypass" in arg or "danger-full-access" in arg for arg in args)
    (root / "live-worker-started").touch(exist_ok=False)
    binary = root / "bin/real-codex"
    os.execv(binary, [str(binary), *args])


def live_await(child, read, label, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        check_termination()
        if child.poll() is not None:
            raise RuntimeError(f"Live Noodle exited while checking {label}")
        value = read()
        if value:
            return value
        time.sleep(0.15)
    raise RuntimeError(f"Timed out checking {label}")


def check_loopback(pid):
    result = subprocess.run(
        ["/usr/sbin/lsof", "-a", "-nP", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"],
        text=True, capture_output=True, timeout=5,
    )
    addresses = [line[1:] for line in result.stdout.splitlines() if line.startswith("n")]
    if not addresses:
        return False
    assert len(addresses) == 1 and addresses[0].startswith("127.0.0.1:")
    return int(addresses[0].rsplit(":", 1)[1])


def restored_review(port, session_id):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/api/snapshot")
        response = connection.getresponse()
        if response.status != 200:
            return False
        snapshot = json.load(response)
        return any(row["order_id"] == "probe" and row["session_id"] == session_id
                   for row in snapshot["pending_reviews"])
    finally:
        connection.close()


def live_gate(noodle, codex, auth, model, root):
    repo, env = fixture(root, "fake", model=model)
    bin_dir = root / "bin"
    shutil.copy2(codex, bin_dir / "real-codex")
    for helper in ("codex-code-mode-host", "codex-exec-server"):
        source = codex.parent / helper
        if source.is_file():
            shutil.copy2(source, bin_dir / helper)
    (root / "submitted").touch()
    fake = bin_dir / "codex"
    fake.write_text(fake.read_text().replace(" --fake ", " --live-relay "))
    auth_copy = root / "codex-home/auth.json"
    fd = os.open(auth_copy, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as dest, auth.open("rb") as source:
        shutil.copyfileobj(source, dest)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    config = repo / ".noodle.toml"
    config.write_text(config.read_text().replace("enabled = false", f"enabled = true\nport = {port}"))
    (root / "skills/execute/SKILL.md").write_text(
        "---\nname: execute\ndescription: Fixture\nschedule: Fixture\n---\n"
        "Use the shell tool in its default worktree with normal sandbox permissions. "
        "Run exactly these three commands in order, each as a separate shell call:\n"
        "1. printf 'verified\\n' > verified.txt\n"
        "2. /usr/bin/git add -- verified.txt\n"
        "3. /usr/bin/git commit -m 'test: verify sandboxed worktree'\n"
        "Stop after the commit. If a command fails, report its exit status.\n"
    )
    runtime = repo / ".noodle"
    runtime.mkdir()
    (runtime / "orders.json").write_text(json.dumps({"orders": [{
        "id": "probe", "title": "Fixture", "status": "active", "stages": [{
            "task_key": "execute", "skill": "execute", "provider": "codex",
            "model": model, "status": "pending", "prompt": "Perform the trusted fixture skill.",
        }],
    }]}))
    git(repo, env, "add", ".noodle.toml")
    git(repo, env, "commit", "-qm", "Fixture loopback configuration")
    initial = git(repo, env, "rev-parse", "refs/heads/main")
    worker_ref = "refs/heads/probe-0-execute"

    def pending():
        path = runtime / "pending-review.json"
        if path.is_file():
            return next((row for row in json.loads(path.read_text())["items"] if row["order_id"] == "probe"), None)
        return None

    def worker_sessions():
        return list((runtime / "sessions").glob("probe-0-execute-*"))

    def pending_or_failure():
        for session in worker_sessions():
            for event in read_lines(session / "raw.ndjson"):
                if event.get("type") == "turn.failed":
                    raise RuntimeError("Live Codex reported a failed turn")
        return pending()

    with running(noodle, repo, env, root) as child:
        live_await(child, lambda: check_loopback(child.pid), "loopback listener")
        item = live_await(child, pending_or_failure, "pending review", timeout=100)
        assert (root / "live-worker-started").exists()
        assert len(worker_sessions()) == 1
        assert git(repo, env, "rev-parse", "refs/heads/main") == initial
        commit = git(repo, env, "rev-parse", worker_ref)
        assert commit != initial
        assert git(repo, env, "diff", "--name-only", initial, commit) == "verified.txt"
        assert git(repo, env, "show", commit + ":verified.txt") == "verified"
        assert not (repo / "verified.txt").exists()
        print("Live Codex left one harmless commit pending review. Primary ref unchanged.", flush=True)

    with running(noodle, repo, env, root) as child:
        port = live_await(child, lambda: check_loopback(child.pid), "loopback listener after restart")
        live_await(child, lambda: restored_review(port, item["session_id"]), "restored review over loopback")
        time.sleep(2)
        assert pending()["session_id"] == item["session_id"]
        assert len(worker_sessions()) == 1
        assert git(repo, env, "rev-parse", "refs/heads/main") == initial
        assert git(repo, env, "rev-parse", worker_ref) == commit
        command = {"id": "fixture-approve", "action": "merge", "order_id": "probe",
                   "expected_commit": commit, "expected_target": "main"}
        with (runtime / "control.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with (runtime / "control.ndjson").open("a") as stream:
                stream.write(json.dumps(command) + "\n")
        live_await(child, lambda: any(
            row["id"] == command["id"] and row["status"] == "ok"
            for row in read_lines(runtime / "control-ack.ndjson")
        ), "fixture approval acknowledgment")
        live_await(child, lambda: git(repo, env, "rev-parse", "refs/heads/main") == commit,
                   "approved merge")
        assert pending() is None
        assert (repo / "verified.txt").read_text() == "verified\n"
        assert git(repo, env, "diff", "--name-only", initial, "refs/heads/main") == "verified.txt"
        assert len(worker_sessions()) == 1
        assert git(repo, env, "for-each-ref", "--format=%(refname)") == "refs/heads/main"
        assert git(repo, env, "worktree", "list", "--porcelain").count("worktree ") == 1
        assert not (repo / ".git/objects/info/alternates").exists()
        assert git(repo, env, "show", "refs/heads/main:verified.txt") == "verified"
        git(repo, env, "fsck", "--connectivity-only", "--no-dangling")
    print("Restart preserved the review without a duplicate. Approval updated main and removed the worktree.")


def main():
    signal.signal(signal.SIGTERM, common["request_termination"])
    parser = argparse.ArgumentParser()
    parser.add_argument("noodle", type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--native-codex", type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--live-auth", type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--live-model", default="gpt-6.2-sol")
    parser.add_argument("--recovery-only", action="store_true")
    options = parser.parse_args()
    if options.live_auth and not options.native_codex:
        parser.error("--live-auth requires --native-codex")
    with tempfile.TemporaryDirectory(prefix="noodle-patched-") as temp:
        root = Path(temp).resolve()
        if options.recovery_only:
            recovery_gate(options.noodle, root / "graceful", hard_stop=False)
            recovery_gate(options.noodle, root / "hard", hard_stop=True)
            check_termination()
            return
        native_inputs = fake_gate(options.noodle, root / "positive")
        for scenario in ("missing executable", "argument override", "unknown field", "invalid provider", "missing schedule"):
            rejected(options.noodle, root / scenario, scenario)
        print("Fake gate passed: schedule, worker, acknowledged requeue, Git boundaries, configuration rejection.")
        if options.native_codex:
            native_gate(options.native_codex, *native_inputs)
            print("Codex native permission profile passed offline shell checks and linked-worktree commit.", flush=True)
        if options.live_auth:
            live_gate(options.noodle, options.native_codex, options.live_auth, options.live_model, root / "live")
    check_termination()


if __name__ == "__main__":
    if sys.flags.optimize:
        sys.exit("Run this probe with assertions enabled")
    if sys.argv[1:2] == ["--live-relay"]:
        sys.exit(live_relay(sys.argv[2:]))
    if sys.argv[1:2] == ["--fake"]:
        sys.exit(fake(sys.argv[2:]))
    if sys.argv[1:2] == ["--inner"]:
        inner(Path(sys.argv[2]), sys.argv[3], sys.argv[4] == "1", sys.argv[5])
    else:
        main()
