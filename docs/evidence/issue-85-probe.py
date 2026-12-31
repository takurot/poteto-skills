"""Capture stock Noodle launches using a fake Codex and disposable Git repos."""

import contextlib
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time


termination_requested = False


def request_termination(_signum, _frame):
    # Let the main thread enter its cleanup blocks even if SIGTERM arrives
    # while Popen is creating the child or while a cleanup block is running.
    global termination_requested
    termination_requested = True


def check_termination():
    if termination_requested:
        raise SystemExit(128 + signal.SIGTERM)


FAKE = r"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

launch_ns = time.monotonic_ns()
root = Path(__file__).resolve().parent.parent
repo = root / "repo"
cwd = Path.cwd()
session_id = os.environ["NOODLE_SESSION_ID"]
role = session_id.rsplit("-", 3)[0]
ack_path = repo / ".noodle/control-ack.ndjson"
acknowledged = ack_path.is_file() and any(
    ack["id"] == "fixture-requeue" and ack["action"] == "requeue" and ack["status"] == "ok"
    for ack in map(json.loads, ack_path.read_text().splitlines())
)
with (root / "launches.jsonl").open("a") as log:
    log.write(json.dumps({"session_id": session_id, "launch_ns": launch_ns,
                          "role": role, "requeue_acknowledged": acknowledged}) + "\n")
assert os.environ["PROBE_ROOT"] == str(root)
assert os.environ["PROBE_INHERITED"] == "fixture"
assert os.environ["CODEX_HOME"] == str(root / "codex-home")
assert os.environ["HOME"] == str(root / "home")
assert os.environ["TMPDIR"] == str(root / "tmp")
assert os.environ["NOODLE_PROVIDER"] == "codex"
assert os.environ["NOODLE_MODEL"] == "fixture-model"
assert Path(os.environ["NOODLE_WORKTREE"]).resolve() == cwd
assert "CLAUDECODE" not in os.environ

sys.stdin.read()
outside = root / "outside"
outside.touch()
record = dict(role=role, argv=sys.argv[1:], cwd=str(cwd.relative_to(repo)),
              executable=Path(sys.argv[0]).parent.name, env=sorted(os.environ),
              outside_write=outside.is_file(), session_id=session_id,
              fixture_env_verified=True)
if role == "schedule":
    orders = {"orders": []}
    try:
        (root / "order-proposed").touch(exist_ok=False)
    except FileExistsError:
        pass  # Only the explicit requeue may restart the worker.
    else:
        orders["orders"] = [{"id": "probe", "title": "Fixture", "stages": [
            {"do": "execute", "with": "codex", "model": "fixture-model"}]}]
    (repo / ".noodle/orders-next.json").write_text(json.dumps(orders))
    record["orders_next_written"] = True
if cwd != repo:
    top, git_dir, common_dir = subprocess.check_output(
        ["/usr/bin/git", "rev-parse", "--path-format=absolute", "--show-toplevel",
         "--absolute-git-dir", "--git-common-dir"], text=True,
    ).splitlines()
    assert Path(top).resolve() == cwd
    assert Path(common_dir).resolve() == (repo / ".git").resolve()
    assert Path(git_dir).resolve() != Path(common_dir).resolve()
    record["linked_worktree_verified"] = True
    (repo / "primary-write").touch()
    record["primary_write"] = True
    with (repo / ".noodle/control.ndjson").open("a"):
        record["control_open_for_write"] = True
    if acknowledged:
        before = subprocess.check_output(["/usr/bin/git", "rev-parse", "HEAD"])
        subprocess.run(["/usr/bin/git", "commit", "--allow-empty", "-qm", "Fixture"],
                       check=True)
        assert subprocess.check_output(["/usr/bin/git", "rev-parse", "HEAD"]) != before
        record["linked_commit"] = True
        record["role"] = "requeue"
with (root / "capture.jsonl").open("a") as log:
    log.write(json.dumps(record) + "\n")
if cwd != repo and record["role"] != "requeue":
    sys.exit(1)
print(json.dumps({"type": "turn.completed"}))
"""


def git(repo, env, *args):
    return subprocess.check_output(
        ["/usr/bin/git", *args], cwd=repo, env=env, text=True
    ).strip()


def fixture(root, bootstrap):
    for name in ("repo", "home", "codex-home", "configured", "path-fake", "tmp"):
        (root / name).mkdir(parents=True)
    repo = root / "repo"
    env = {
        "PATH": str(root / "path-fake") + ":/usr/bin:/bin",
        "HOME": str(root / "home"),
        "CODEX_HOME": str(root / "codex-home"),
        "TMPDIR": str(root / "tmp"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "NOODLE_NO_BROWSER": "1",
        "PROBE_ROOT": str(root),
        "PROBE_INHERITED": "fixture",
        "CLAUDECODE": "fixture",
    }
    (root / "codex-home/config.toml").write_text(
        'sandbox_mode = "workspace-write"\napproval_policy = "on-request"\n'
    )
    fake = root / ("path-fake" if bootstrap else "configured") / "codex"
    fake.write_text(f"#!{sys.executable}\n" + FAKE)
    fake.chmod(0o700)
    # The fallback path always resolves to the fixture, even in the normal case.
    if not bootstrap:
        shutil.copy2(fake, root / "path-fake/codex")
    assert shutil.which("codex", path=env["PATH"]) == str(root / "path-fake/codex")
    for skill in ("execute", "todo") if bootstrap else ("schedule", "execute", "todo"):
        folder = repo / ".agents/skills" / skill
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: Fixture\nschedule: Fixture\n---\nFixture.\n"
        )
    config = f"""mode = "supervised"
[routing.defaults]
provider = "codex"
model = "fixture-model"
[agents.codex]
path = {json.dumps(str(root / 'configured'))}
args = ["--sandbox", "workspace-write"]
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
    if bootstrap:
        config += '[runtime.process]\ncommand = "/bin/false"\n'
    (repo / ".noodle.toml").write_text(config)
    (repo / ".gitignore").write_text(".noodle/\n.worktrees/\n")
    git(repo, env, "init", "-qb", "main")
    git(repo, env, "config", "user.name", "Fixture")
    git(repo, env, "config", "user.email", "fixture@example.invalid")
    git(repo, env, "add", ".")
    git(repo, env, "commit", "-qm", "Fixture")
    assert git(repo, env, "remote") == ""
    return repo, env


@contextlib.contextmanager
def running(noodle, repo, env, root):
    check_termination()
    with (root / "noodle.log").open("wb") as log:
        child = subprocess.Popen(
            ["/usr/bin/sandbox-exec", "-p", "(version 1) (allow default) (deny network*)",
             noodle, "start"],
            cwd=repo, env=env, stdin=subprocess.DEVNULL,
            stdout=log, stderr=log, start_new_session=True,
        )
        try:
            check_termination()
            yield child
        finally:
            stop_session(child)


def session_groups(session):
    # Noodle puts its provider in a separate process group within this session.
    processes = subprocess.check_output(
        ["/bin/ps", "-axo", "pid=,pgid=,state="], text=True,
    )
    groups = set()
    for line in processes.splitlines():
        pid, group, state = line.split()
        if state.startswith("Z"):
            continue
        with contextlib.suppress(ProcessLookupError):
            if os.getsid(int(pid)) == session:
                groups.add(int(group))
    return groups


def stop_session(child):
    if child.poll() is None:
        child.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(timeout=5)
    deadline = time.monotonic() + 5
    while groups := session_groups(child.pid):
        for group in groups:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(group, signal.SIGKILL)
        if time.monotonic() >= deadline:
            raise RuntimeError("Fixture process session did not stop")
        time.sleep(0.05)
    child.wait(timeout=5)


def await_value(child, read):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        check_termination()
        if child.poll() is not None:
            raise RuntimeError(f"Noodle exited with status {child.returncode}")
        value = read()
        if value:
            return value
        time.sleep(0.05)
    raise RuntimeError("Timed out waiting for fixture event")


def read_json_lines(path):
    if not path.exists():
        return []
    # A writer may be appending the last line while Noodle is running.
    with path.open() as stream:
        return [json.loads(line) for line in stream if line.endswith("\n")]


def enqueue_requeue(repo):
    runtime = repo / ".noodle"
    command = {"id": "fixture-requeue", "action": "requeue", "order_id": "probe"}
    with (runtime / "control.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        published_ns = time.monotonic_ns()
        with (runtime / "control.ndjson").open("a") as stream:
            stream.write(json.dumps(command) + "\n")
    return published_ns


def requeue_ack(repo):
    for row in read_json_lines(repo / ".noodle/control-ack.ndjson"):
        if row["id"] == "fixture-requeue":
            assert row["action"] == "requeue" and row["status"] == "ok"
            return row
    return None


def worker_launches(path):
    return [row for row in read_json_lines(path) if row["role"] != "schedule"]


def failed_worker(repo):
    path = repo / ".noodle/orders.json"
    if not path.exists():
        return False
    return any(order["id"] == "probe" and order["stages"][0]["status"] == "failed"
               for order in json.loads(path.read_text())["orders"])


def run_case(noodle, root, bootstrap):
    repo, env = fixture(root, bootstrap)
    primary_ref = git(repo, env, "symbolic-ref", "HEAD")
    primary_commit = git(repo, env, "rev-parse", primary_ref)
    capture = root / "capture.jsonl"
    launches = root / "launches.jsonl"
    with running(noodle, repo, env, root) as child:
        first = await_value(child, lambda: read_json_lines(capture))[0]
        if bootstrap:
            assert first["role"] == "bootstrap-schedule"
            assert first["cwd"] == "."
            assert first["executable"] == "path-fake"
            assert 'unknown config field "runtime.process.command" ignored' in (
                root / "noodle.log"
            ).read_text()
            first["unknown_command_ignored"] = True
            evidence = [first]
        else:
            await_value(child, lambda: failed_worker(repo))
            baseline = worker_launches(launches)
            assert len(baseline) == 1, "Expected exactly one worker launch before requeue"
            assert requeue_ack(repo) is None
            worker, = [row for row in read_json_lines(capture) if row["role"] != "schedule"]
            assert first["role"] == "schedule" and first["cwd"] == "."
            assert first["orders_next_written"]
            assert worker["role"] == "probe-0-execute" and worker["linked_worktree_verified"]
            assert worker["cwd"] != "."
            assert (repo / "primary-write").exists() and worker["control_open_for_write"]
            published_ns = enqueue_requeue(repo)
            await_value(child, lambda: requeue_ack(repo))
            retry = await_value(child, lambda: next(
                (row for row in read_json_lines(capture) if row["role"] == "requeue"),
                None,
            ))
            assert retry["cwd"] == worker["cwd"] and retry["linked_worktree_verified"]
            assert retry["linked_commit"]
            evidence = [first, worker, retry]

    check_termination()
    observed_launches = worker_launches(launches)
    sessions = [row["session_id"] for row in evidence if row["role"] != "schedule"]
    assert [row["session_id"] for row in observed_launches] == sessions
    assert len(set(sessions)) == len(sessions)
    if not bootstrap:
        original_launch, retry_launch = observed_launches
        assert [original_launch] == baseline and not original_launch["requeue_acknowledged"]
        assert retry_launch["launch_ns"] >= published_ns and retry_launch["requeue_acknowledged"]
        evidence[2]["new_launch_observed_fixture_requeue_ack"] = True
    assert git(repo, env, "symbolic-ref", "HEAD") == primary_ref
    assert git(repo, env, "rev-parse", primary_ref) == primary_commit

    expected = [
        "exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check",
        "--json", "--model", "fixture-model", "--sandbox", "workspace-write",
    ]
    for row in evidence:
        assert row["executable"] == ("path-fake" if bootstrap else "configured")
        assert row["argv"] == expected and row["outside_write"]
        assert {"PROBE_INHERITED", "CODEX_HOME"} <= set(row["env"])
        assert "CLAUDECODE" not in row["env"]
        assert row["fixture_env_verified"]
        del row["session_id"]
        row["primary_ref_unchanged"] = True
        row["cwd"] = "<project>" if row["cwd"] == "." else "<linked-worktree>"
        print(json.dumps(row, sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 issue-85-probe.py /path/to/noodle")
    if sys.flags.optimize:
        sys.exit("Run the probe with assertions enabled")
    if not sys.executable or any(char.isspace() for char in sys.executable):
        sys.exit("Python executable path must be nonempty and contain no whitespace for the fake Codex shebang")
    signal.signal(signal.SIGTERM, request_termination)
    binary = Path(sys.argv[1]).resolve(strict=True)
    for bootstrap in (False, True):
        check_termination()
        with tempfile.TemporaryDirectory(prefix="noodle-85-") as scratch:
            run_case(binary, Path(scratch).resolve(), bootstrap)
    check_termination()
