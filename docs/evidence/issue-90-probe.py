"""Prove one delegated Noodle order in a remote-free macOS fixture."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


BASE = runpy.run_path(str(Path(__file__).with_name("issue-88-installed-probe.py")))
ROOT = Path(__file__).resolve().parents[2]
TASK = "fixture-1"


def private_login(root, name, auth):
    home = root / name
    home.mkdir(mode=0o700)
    (home / "config.toml").touch()
    with os.fdopen(os.open(home / "auth.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as output:
        with auth.open("rb") as source:
            shutil.copyfileobj(source, output)
    return home


def smoke(args, root):
    repo = root / "repo"
    repo.mkdir()
    authority = root / "authority"
    authority.mkdir(mode=0o700)
    worker_home = private_login(root, "worker-home", args.auth)
    reviewer_home = private_login(root, "reviewer-home", args.auth)
    env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null"}
    broker_env = env.copy()
    if auth := os.environ.get("OPENAI_RESPONSES_API_KEY"):
        broker_env["OPENAI_RESPONSES_API_KEY"] = auth

    def run(command):
        return BASE["run"](command, repo, env)

    def git(*words):
        return run(["/usr/bin/git", *words])

    helper = [sys.executable, "-IB", str(args.helper.resolve(strict=True)), "--project", str(repo)]

    def cli(*words):
        return run([*helper, *words])

    git("init", "-qb", "main")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    (repo / "flag.py").write_text("FLAG = False\n")
    git("add", "flag.py")
    git("commit", "-qm", "Fixture")
    assert not git("remote")
    cli("init", "--codex-dir", args.codex.parent, "--model", args.worker_model or args.model)
    git("add", ".gitignore", ".noodle.toml")
    git("commit", "-qm", "Fixture project configuration")
    base = git("rev-parse", "HEAD")

    task = ("In the assigned worktree, update flag.py from FLAG = False to FLAG = True and commit "
            "the single changed file using sandboxed Git. Run /usr/bin/grep -Fxq 'FLAG = True' flag.py "
            "before committing. The project is an isolated verification fixture.")
    if args.poteto_skill:
        planner = private_login(root, "planner-home", args.auth)
        plan_file = root / "plan.json"
        plan = [*helper, "delegate-plan", "--planner-home", planner, "--codex-dir", args.codex.parent,
                "--model", args.model, "--poteto-skill", args.poteto_skill.resolve(strict=True),
                "--request", task]
        with plan_file.open("wb") as stdout, subprocess.Popen(
            plan, cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=stdout,
            stderr=subprocess.DEVNULL, start_new_session=True,
        ) as child:
            try:
                BASE["wait_for"](lambda: child.poll() is not None, "isolated planner", timeout=150)
                assert child.returncode == 0, "isolated planner could not execute"
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait(timeout=10)
                BASE["STOP"](child)
        assert json.loads(plan_file.read_text())["planner_session"]
        print("Isolated poteto-mode planner returned a task proposal.", flush=True)
    cli("add", TASK, task)
    policy = root / "policy.json"
    policy.write_text(json.dumps({"test": ["/usr/bin/grep", "-Fxq", "FLAG = True", "flag.py"],
                                   "ocr": str(args.ocr), "model": args.model, "timeout": args.timeout}))
    cli("delegate-register", "--authority", authority, "--issue", "90", "--task", TASK,
        "--target-ref", "refs/heads/main", "--expires-at", str(int(time.time()) + 120 + 5 * args.timeout), "--policy", policy)
    native = ["--noodle", args.noodle, "--codex-home", worker_home]
    start = [*helper, "start", *native, "--authority", authority]
    assert json.loads(cli("doctor", *native, "--authority", authority))["ready"]
    no_authority = subprocess.run([*helper, "doctor", *native], cwd=repo, env=env,
                                  capture_output=True, timeout=20)
    assert no_authority.returncode and b"delegated mode" in no_authority.stderr

    runtime = repo / ".noodle"
    wait_for, running = BASE["wait_for"], BASE["running"]
    pending, terminal_only = BASE["pending_review"], BASE["terminal_only"]
    with running(start, root, repo, env) as child:
        wait_for(lambda: terminal_only(runtime, child), "terminal-only control", child=child)
        item = wait_for(lambda: pending(runtime), "worker review", child=child, timeout=args.timeout)
        branch = item["worktree_name"]
        commit = git("rev-parse", "refs/heads/" + branch)
        events = runtime / "sessions" / item["session_id"] / "raw.ndjson"
        first = json.loads(events.read_text().splitlines()[0])
        assert first["type"] == "thread.started"
        worker_thread = first["thread_id"]
        assert git("diff", "--name-only", base, commit) == "flag.py"
        assert git("show", commit + ":flag.py") == "FLAG = True"
        assert git("rev-parse", "HEAD") == base
        human = subprocess.run([*helper, "approve", TASK, commit, "--retry"], cwd=repo, env=env,
                               capture_output=True, timeout=20)
        assert human.returncode and b"delegated mode" in human.stderr
        raw = {"id": "fixture-raw", "action": "merge", "order_id": TASK,
               "expected_commit": commit, "expected_target": "main"}
        (runtime / "control.ndjson").write_text(json.dumps(raw) + "\n")
        time.sleep(2)
        assert child.poll() is None
        assert pending(runtime)["session_id"] == item["session_id"]
        assert git("rev-parse", "HEAD") == base
    print("Worker reached review, main stayed at base, human and raw approval were refused.", flush=True)

    with running(start, root, repo, env) as child:
        wait_for(lambda: terminal_only(runtime, child), "terminal-only restart", child=child)
        restored = wait_for(lambda: pending(runtime), "worker review restored", child=child)
        assert restored["session_id"] == item["session_id"]
        checkout = repo / ".worktrees" / branch
        assert git("-C", str(checkout), "rev-parse", "--show-toplevel") == str(checkout)
        assert git("-C", str(checkout), "rev-parse", "HEAD") == commit
        assert git("rev-parse", "HEAD") == base
        review = [*helper, "delegate-review", "--authority", authority, "--codex-dir", args.codex.parent,
                  "--reviewer-home", reviewer_home, "--wait", str(args.timeout)]
        with running(review, root, repo, broker_env) as broker:
            wait_for(lambda: broker.poll() is not None, "review broker completion", timeout=3 * args.timeout)
            assert broker.returncode == 0, "trusted broker failed"
        result_path = authority / "result.json"
        review_record = json.loads((authority / "review.json").read_text())
        assert review_record["status"] == "approved", (
            f"broker decision: {review_record['status']}, stage: {review_record.get('verification_stage')}"
        )
        wait_for(lambda: result_path.exists() and json.loads(result_path.read_text())["status"] in ("merged", "blocked"),
                 "delegated acknowledgment", child=child)
        result = json.loads(result_path.read_text())
        assert result["status"] == "merged", f"Noodle result: {result['status']}"
        operation = result["operation_id"]
        record = json.loads((authority / "apply.json").read_text())
        assert record["worker_session_id"] == item["session_id"]
        assert record["reviewer_session_id"] != worker_thread
        assert [record[key] for key in ("base", "commit", "target_ref")] == [base, commit, "refs/heads/main"]
        assert git("rev-parse", "refs/heads/main") == commit
        assert (repo / "flag.py").read_text() == "FLAG = True\n"
        assert not (repo / ".worktrees" / branch).exists()
        receipt_ref = "refs/noodle/delegated/" + operation
        assert git("for-each-ref", "--format=%(refname)").splitlines() == ["refs/heads/main", receipt_ref]
        lease = json.loads((authority / "lease.json").read_text())
        assert git("cat-file", "blob", receipt_ref).splitlines() == [
            "noodle-delegated-review-v1", operation, "refs/heads/" + branch,
            "refs/heads/main", base, commit, str(lease["expires_at"]),
        ]
        assert record["operation_id"] == review_record["operation_id"] == operation
        assert len(list((runtime / "sessions").glob(TASK + "-0-execute-*"))) == 1
        assert terminal_only(runtime, child)
        assert json.loads((runtime / "backlog.json").read_text())[0]["status"] == "done"
    print("Independent Codex review approved; exact ref advance, receipt, and worktree cleanup passed.")
    print("Noodle SHA-256 " + hashlib.sha256(args.noodle.read_bytes()).hexdigest())


def main():
    if sys.flags.optimize:
        sys.exit("Run this probe with assertions enabled")
    signal.signal(signal.SIGTERM, BASE["COMMON"]["request_termination"])
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("noodle", "codex", "ocr", "auth"):
        parser.add_argument("--" + name, required=True, type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--helper", type=Path,
                        default=ROOT / "skills-personal/src/noodle/scripts/noodle_project.py")
    parser.add_argument("--poteto-skill", type=Path)
    parser.add_argument("--model", default="gpt-6.2-sol")
    parser.add_argument("--worker-model")
    parser.add_argument("--timeout", type=int, default=150)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="poteto-noodle-90-") as directory:
        try:
            smoke(args, Path(directory).resolve())
        except (OSError, RuntimeError, subprocess.SubprocessError, AssertionError) as error:
            parser.exit(1, f"delegated smoke failed: {error}\n")


if __name__ == "__main__":
    main()
