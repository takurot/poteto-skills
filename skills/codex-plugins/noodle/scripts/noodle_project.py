"""Initialize and operate an explicit, supervised Noodle project."""

import argparse
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import tomllib

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
sys.path.insert(0, str(TEMPLATES))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from backlog import change, file_lock, load, regular_bytes, valid_task_id, write_atomic


NOODLE_SHA256 = "ec6f3733d804132e35c26c25f462aef666f55472920fec53f2ae6b41040d7138"
CODEX_SHA256 = {
    "codex": "80203a1d83c9e8ec14ae4089f33adc3cd0d9df1007498cb129f14b2fe811316c",
    "codex-code-mode-host": "00038cc642d3e9ffe1d0418f984aa3c2947639db734116958d767293149fecad",
    "codex-exec-server": "c5f609284de26e22f5bd89af8e56a0cb5c5060fc3f4683471e5f69803a1e3989",
}
TASK_SKILLS = ("schedule", "execute", "todo")
MODEL = "gpt-6.2-sol"
GIT_ENV = {
    "PATH": "/usr/bin:/bin",
    "HOME": str(Path.home()),
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_ATTR_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ALLOW_PROTOCOL": "",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_CONFIG_COUNT": "4",
    "GIT_CONFIG_KEY_0": "core.hooksPath",
    "GIT_CONFIG_VALUE_0": "/dev/null",
    "GIT_CONFIG_KEY_1": "core.fsmonitor",
    "GIT_CONFIG_VALUE_1": "false",
    "GIT_CONFIG_KEY_2": "commit.gpgSign",
    "GIT_CONFIG_VALUE_2": "false",
    "GIT_CONFIG_KEY_3": "gc.auto",
    "GIT_CONFIG_VALUE_3": "0",
}


def git(project, *args, required=True):
    result = subprocess.run(
        ["/usr/bin/git", *args], cwd=project, env=GIT_ENV,
        capture_output=True, text=True, timeout=10,
    )
    if result.returncode:
        if required:
            raise ValueError(f"Git could not verify {args[0]}")
        return ""
    return result.stdout.strip()


def real_directory(path):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError(f"conflict: expected a real directory at {path.name}")


def layout(project):
    if not project.is_dir() or git(project, "rev-parse", "--show-toplevel") != str(project):
        raise ValueError("select the root of a Git checkout")
    if git(project, "rev-parse", "--absolute-git-dir") != str(project / ".git"):
        raise ValueError("select the primary checkout with its own .git directory")
    real_directory(project / ".git")
    real_directory(project / ".worktrees")
    real_directory(project / ".noodle")
    if git(project, "ls-files", "--", ".noodle", ".worktrees"):
        raise ValueError("conflict: Git is already tracking a Noodle runtime file")
    return project / ".noodle"


def optional_bytes(path):
    try:
        return regular_bytes(path)
    except FileNotFoundError:
        return None


def config_for(codex_dir, model):
    if not isinstance(codex_dir, str) or not isinstance(model, str):
        raise ValueError("invalid Codex directory or model")
    if codex_dir and not Path(codex_dir).is_absolute():
        raise ValueError("Codex directory must be absolute")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", model):
        raise ValueError("invalid Codex model identifier")
    adapter = shlex.join([str(Path(sys.executable).resolve()), "-IB", str(TEMPLATES / "backlog.py")])
    return f'''mode = "supervised"

[routing.defaults]
provider = "codex"
model = {json.dumps(model)}

[agents.codex]
path = {json.dumps(codex_dir, ensure_ascii=False)}

[skills]
paths = [{json.dumps(str(TEMPLATES), ensure_ascii=False)}]

[runtime]
default = "process"

[runtime.process]
max_concurrent = 1

[concurrency]
max_concurrency = 1

[adapters.backlog]
skill = "todo"

[adapters.backlog.scripts]
sync = {json.dumps(adapter + " sync", ensure_ascii=False)}
done = {json.dumps(adapter + " done", ensure_ascii=False)}
add = "false"
edit = "false"

[server]
enabled = false
'''


def settings(data):
    config = tomllib.loads(data.decode())
    codex_dir = config.get("agents", {}).get("codex", {}).get("path", "")
    model = config.get("routing", {}).get("defaults", {}).get("model", MODEL)
    expected = config_for(codex_dir, model)
    if config != tomllib.loads(expected):
        raise ValueError("configuration conflict: expected the managed supervised process configuration")
    return codex_dir, model


def initialize(project, state, codex_dir, model):
    with file_lock(project / ".git/poteto-noodle-init.lock"):
        config_path = project / ".noodle.toml"
        current = optional_bytes(config_path)
        if current is not None:
            old_dir, old_model = settings(current)
        else:
            old_dir, old_model = "", MODEL
        desired = config_for(codex_dir if codex_dir is not None else old_dir, model or old_model)
        changed = current is None or tomllib.loads(current.decode()) != tomllib.loads(desired)
        if current is not None and changed and (old_dir or model and model != old_model):
            raise ValueError("configuration conflict: existing Codex directory or model differs")
        files = {
            state / "skills" / name / "SKILL.md": regular_bytes(TEMPLATES / name / "SKILL.md")
            for name in TASK_SKILLS
        }
        for path, expected in files.items():
            real_directory(path.parent.parent)
            real_directory(path.parent)
            existing = optional_bytes(path)
            if existing is not None and existing != expected:
                raise ValueError(f"skill conflict: {path.parent.name}")
        real_directory(project / ".agents")
        real_directory(project / ".agents/skills")
        for name in TASK_SKILLS:
            if os.path.lexists(project / ".agents/skills" / name):
                raise ValueError(f"project task-type conflict: {name}")
        backlog = state / "backlog.json"
        if os.path.lexists(backlog):
            load(backlog)
        optional_bytes(state / "backlog.lock")
        ignore = project / ".gitignore"
        old_ignore = optional_bytes(ignore) or b""
        rules = ((".noodle/", ".noodle/"), (".worktrees", ".worktrees"))
        missing = [rule.encode() for rule, sample in rules
                   if not git(project, "check-ignore", "--no-index", "--", sample, required=False)]
        if missing:
            separator = b"\n" if old_ignore and not old_ignore.endswith(b"\n") else b""
            write_atomic(ignore, old_ignore + separator + b"\n".join(missing) + b"\n")
        for path, expected in files.items():
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(path, expected)
        if not backlog.exists():
            with file_lock(state / "backlog.lock"):
                if not backlog.exists():
                    write_atomic(backlog, b"[]\n")
        if changed:
            write_atomic(config_path, desired.encode())
    print("Noodle project initialized")


def approved_executable(path, expected, label):
    if path.is_symlink() or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError(f"{label}: expected an explicit regular executable")
    data = regular_bytes(path)
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"{label}: executable digest is unsupported")
    return data


def integration_branch(project):
    ref = git(project, "symbolic-ref", "-q", "refs/remotes/origin/HEAD", required=False)
    branch = ref.removeprefix("refs/remotes/origin/")
    if branch == ref or branch.startswith("-"):
        branch = "main"
    target = f"refs/heads/{branch}"
    if git(project, "symbolic-ref", "HEAD") != target:
        raise ValueError(f"check out the integration branch {branch}")
    git(project, "rev-parse", "--verify", target + "^{commit}")
    return branch


def verify_git_config(project):
    hooks = project / ".git/hooks"
    real_directory(hooks)
    if hooks.exists() and any(
        path.is_symlink() or os.access(path, os.X_OK)
        for path in hooks.iterdir() if not path.name.endswith(".sample")
    ):
        raise ValueError("active project Git hooks are unsupported")
    local_keys = git(project, "config", "--local", "--no-includes", "--name-only", "--list").lower()
    for key in local_keys.splitlines():
        if (key.startswith(("include", "filter.", "extensions.", "diff."))
                or key in ("core.hookspath", "core.fsmonitor", "core.attributesfile")
                or key.startswith("branch.") and key.endswith(".mergeoptions")
                or key.startswith("merge.") and key.endswith(".driver")):
            raise ValueError("project Git configuration contains an unsupported external integration")


def inspect_start(project, state, binary, home):
    verify_git_config(project)
    if not platform.system() == "Darwin" or platform.machine() != "arm64":
        raise ValueError("this Noodle distribution requires macOS arm64")
    data = approved_executable(binary, NOODLE_SHA256, "Noodle")
    codex_dir, _ = settings(regular_bytes(project / ".noodle.toml"))
    if not codex_dir:
        raise ValueError("initialize with the supported Codex directory")
    directory = Path(codex_dir)
    if directory.resolve() != directory or directory.is_relative_to(project):
        raise ValueError("Codex directory must resolve outside the project")
    suite = {filename: approved_executable(directory / filename, digest, filename)
             for filename, digest in CODEX_SHA256.items()}
    if home is None or home.is_symlink():
        raise ValueError("supply an isolated --codex-home")
    home = home.resolve(strict=True)
    user_home = Path.home().resolve()
    if (home == user_home or home.is_relative_to(user_home) or user_home.is_relative_to(home)
            or home.is_relative_to(project) or project.is_relative_to(home)):
        raise ValueError("Codex home must be separate from the project and the user home")
    if any(home.is_relative_to(path) or path.is_relative_to(home)
           for path in (TEMPLATES.parent, directory)):
        raise ValueError("Codex home must be separate from the installed plugin and Codex binaries")
    if not home.is_dir() or home.stat().st_mode & 0o077:
        raise ValueError("Codex home must be a private directory")
    regular_bytes(home / "config.toml")
    if (home / "auth.json").lstat().st_mode & 0o077:
        raise ValueError("Codex authentication file must be private")
    if not stat.S_ISREG((home / "auth.json").lstat().st_mode):
        raise ValueError("Codex authentication file must be regular")
    if os.path.lexists(project / ".codex") or TEMPLATES.is_relative_to(project):
        raise ValueError("project Codex overrides are unsupported and trusted templates must be external")
    for name in TASK_SKILLS:
        trusted = regular_bytes(TEMPLATES / name / "SKILL.md")
        if regular_bytes(state / "skills" / name / "SKILL.md") != trusted:
            raise ValueError(f"skill conflict: {name}")
    for identity in ("user.name", "user.email"):
        if not git(project, "config", "--local", "--get", identity):
            raise ValueError(f"set a nonblank {identity} in the local Git configuration")
    for lockfile, tool in (
        ("package-lock.json", "npm"), ("pnpm-lock.yaml", "pnpm"),
        ("bun.lock", "bun"), ("bun.lockb", "bun"), ("yarn.lock", "yarn"),
    ):
        if (project / lockfile).exists() and shutil.which(tool, path=GIT_ENV["PATH"]):
            raise ValueError("Noodle would run a dependency installer outside the worker sandbox")
    load(state / "backlog.json")
    return data, suite, home, integration_branch(project)


def status(project, state):
    initialized = optional_bytes(project / ".noodle.toml") is not None
    result = {"initialized": initialized}
    for name, key in (("status.json", "loop"), ("pending-review.json", "review")):
        data = optional_bytes(state / name)
        if data is not None:
            value = json.loads(data)
            if key == "review":
                result["pending_reviews"] = [
                    {k: item[k] for k in ("order_id", "worktree_name", "reason", "session_id") if k in item}
                    for item in value.get("items", [])
                ]
            else:
                result[key] = {k: value[k] for k in ("state", "mode") if k in value}
    print(json.dumps(result, ensure_ascii=False))


def approve(project, state, task_id, commit, retry):
    settings(regular_bytes(project / ".noodle.toml"))
    verify_git_config(project)
    target = integration_branch(project)
    if not valid_task_id(task_id):
        raise ValueError("invalid task ID")
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
        raise ValueError("approval requires the full reviewed Git commit")
    target_hash = hashlib.sha256(target.encode()).hexdigest()
    prefix = f"poteto-approve-{task_id}-{commit}-{target_hash}-"
    with file_lock(state / "control.lock"):
        if os.path.lexists(state / "delegated-mode"):
            raise ValueError("human approval is disabled in delegated mode")
        failed = set()
        for filename in ("control.ndjson", "control-ack.ndjson"):
            for line in (optional_bytes(state / filename) or b"").splitlines():
                record = json.loads(line)
                command_id = record.get("id", "")
                if not command_id.startswith(prefix):
                    continue
                if record.get("status") == "error":
                    failed.add(command_id)
                    continue
                print(command_id)
                return
        if failed and not retry:
            raise ValueError("the approval command was rejected; use --retry after resolving the cause")
        pending = json.loads(regular_bytes(state / "pending-review.json"))
        review = next((row for row in pending["items"] if row["order_id"] == task_id), None)
        if review is None:
            raise ValueError("no pending review for this task")
        name = review["worktree_name"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise ValueError("invalid review worktree")
        if git(project, "rev-parse", "--verify", f"refs/heads/{name}^{{commit}}") != commit:
            raise ValueError("the worker ref differs from the reviewed commit")
        path = state / "control.ndjson"
        queued = optional_bytes(path) or b""
        if queued and not queued.endswith(b"\n"):
            raise ValueError("incomplete Noodle control queue")
        command_id = f"{prefix}{len(failed) + 1}"
        command = {"id": command_id, "action": "merge", "order_id": task_id,
                   "expected_commit": commit, "expected_target": target}
        write_atomic(path, queued + (json.dumps(command) + "\n").encode())
    print(command_id)


def start(project, image, suite, home, authority=None):
    with tempfile.TemporaryDirectory(prefix="poteto-noodle-") as temp:
        private = Path(temp).resolve(strict=True)
        for name, contents in {"noodle": image, **suite}.items():
            path = private / name
            path.write_bytes(contents)
            path.chmod(0o700)
        child = None
        pending_signal = None

        def forward(signum, _frame):
            nonlocal pending_signal
            pending_signal = signum
            if child is not None and child.poll() is None:
                with suppress(ProcessLookupError):
                    child.send_signal(signum)

        previous = {signum: signal.signal(signum, forward)
                    for signum in (signal.SIGINT, signal.SIGTERM)}
        try:
            env = {**GIT_ENV, "NOODLE_CODEX_HOME": str(home), "NOODLE_NO_BROWSER": "1",
                   "NOODLE_CODEX_EXEC_DIR": str(private)}
            if authority is not None:
                env["NOODLE_DELEGATED_DIR"] = str(authority)
            child = subprocess.Popen(
                [str(private / "noodle"), "start"], cwd=project, start_new_session=True,
                env=env,
            )
            if pending_signal is not None:
                forward(pending_signal, None)
            return child.wait()
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    actions = parser.add_subparsers(dest="action", required=True)
    setup = actions.add_parser("init")
    setup.add_argument("--codex-dir", type=Path)
    setup.add_argument("--model")
    task = actions.add_parser("add")
    task.add_argument("id")
    task.add_argument("title")
    actions.add_parser("status")
    for action in ("doctor", "start"):
        launch = actions.add_parser(action)
        launch.add_argument("--noodle", required=True, type=Path)
        launch.add_argument("--codex-home", type=Path)
        launch.add_argument("--authority", type=Path)
    approval = actions.add_parser("approve")
    approval.add_argument("id")
    approval.add_argument("commit")
    approval.add_argument("--retry", action="store_true")
    from noodle_delegation import add_arguments, operator_command, revoke, validate_start
    add_arguments(actions)
    args = parser.parse_args()
    try:
        if args.action == "delegate-revoke":
            revoke(args.authority, args.project.resolve())
            return
        project = args.project.resolve(strict=True)
        state = layout(project)
        if args.action == "init":
            codex_dir = str(args.codex_dir.resolve(strict=True)) if args.codex_dir else None
            initialize(project, state, codex_dir, args.model)
        elif args.action == "add":
            settings(regular_bytes(project / ".noodle.toml"))
            with file_lock(state / "control.lock"):
                if os.path.lexists(state / "delegated-mode"):
                    raise ValueError("task registration is disabled in delegated mode")
                print(json.dumps(change(state, "add", args.id, args.title), ensure_ascii=False))
        elif args.action == "status":
            status(project, state)
        elif args.action == "approve":
            approve(project, state, args.id, args.commit, args.retry)
        elif args.action.startswith("delegate-"):
            signal.signal(signal.SIGTERM, signal.default_int_handler)
            operator_command(args, project, state)
        else:
            image, suite, home, branch = inspect_start(project, state, args.noodle, args.codex_home)
            if args.action == "doctor":
                validate_start(project, state, args.authority, home)
                print(json.dumps({"ready": True, "integration_branch": branch}))
                return
            with file_lock(state / "operator.lock", wait=False):
                validate_start(project, state, args.authority, home)
                raise SystemExit(start(project, image, suite, home, args.authority))
    except (OSError, ValueError, AttributeError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        raise SystemExit(130)


if __name__ == "__main__":
    cli()
