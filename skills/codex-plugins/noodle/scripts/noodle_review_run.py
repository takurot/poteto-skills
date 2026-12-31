"""Run isolated Noodle review and test processes from the trusted launcher."""

from contextlib import contextmanager, suppress
import json
import math
import os
from pathlib import Path
import platform
import re
import selectors
import signal
import stat
import subprocess
import tempfile
import time


SANDBOX = "/usr/bin/sandbox-exec"
LIMIT = 2 * 1024 * 1024
SESSION_ID = re.compile(
    r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}"
)
VERDICTS = ("approved", "changes_requested", "undecided")


def _sandbox_profile(directories, files=(), writable=(), *, provider=False):
    subpaths = (
        "/bin", "/usr/bin", "/usr/libexec", "/private/var/select",
        "/Library/Developer/CommandLineTools", *map(str, directories),
    )
    read_rules = [f"(subpath {json.dumps(path)})" for path in subpaths]
    read_rules.extend(f"(literal {json.dumps(str(path))})" for path in files)
    write_rules = [f"(subpath {json.dumps(str(path))})" for path in writable]
    rules = [
        '(version 1)(deny default)(import "system.sb")',
        "(allow process-exec process-fork)(allow file-read-metadata)",
        "(deny syscall-unix (syscall-number SYS_setsid))",
        "(deny syscall-unix (syscall-number SYS_setpgid))",
        f"(allow file-read* file-map-executable {' '.join(read_rules)})",
        "(deny file-write*)",
        f"(allow file-write* {' '.join(write_rules)})",
        '(allow file-write-data (literal "/dev/null") (literal "/dev/zero"))',
    ]
    if provider:
        rules.extend((
            '(allow file-read* (subpath "/private/etc/ssl") (literal "/private/etc/hosts")'
            ' (literal "/private/var/run/resolv.conf"))',
            '(allow mach-lookup (global-name "com.apple.mDNSResponder"'
            ' "com.apple.SystemConfiguration.configd" "com.apple.SecurityServer"))',
            '(allow network-outbound (remote tcp) (remote udp)'
            ' (literal "/private/var/run/mDNSResponder"))',
        ))
    else:
        rules.append("(deny network*)(deny mach-lookup)")
    return "\n".join(rules)


def _env(home, tmp):
    return {
        "PATH": "/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(tmp),
        "LC_ALL": "C", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
    }


def _validate_run(command, timeout):
    if platform.system() != "Darwin" or not os.access(SANDBOX, os.X_OK):
        raise ValueError("delegated review requires the macOS sandbox")
    if not math.isfinite(timeout) or not 0 < timeout <= 3600:
        raise ValueError("review command timeout is outside the supported range")
    if not command or not Path(command[0]).is_absolute():
        raise ValueError("review commands require an explicit executable")
    binary = Path(command[0]).resolve(strict=True)
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError("review command is not a regular executable")
    return binary


@contextmanager
def _isolated_process(command, profile, **options):
    process = subprocess.Popen(
        [SANDBOX, "-p", profile, *command], start_new_session=True,
        stderr=subprocess.DEVNULL, **options,
    )
    try:
        yield process
    finally:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        if process.stdout is not None:
            process.stdout.close()


def run_candidate_tests(checkout: Path, command: tuple[str, ...], timeout: float) -> bool:
    """Test a throwaway Git export with a fixed command and no credentials or network."""
    try:
        binary = _validate_run(command, timeout)
        checkout = checkout.resolve(strict=True)
        if not checkout.is_dir() or os.path.lexists(checkout / ".git"):
            raise ValueError("expected an exported checkout")
        with tempfile.TemporaryDirectory(prefix="poteto-noodle-test-") as directory:
            private = Path(directory).resolve()
            profile = _sandbox_profile(
                (checkout, private), files=(binary,), writable=(checkout, private)
            )
            with _isolated_process(
                [binary, *command[1:]], profile, cwd=checkout, env=_env(private, private),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            ) as child:
                deadline = time.monotonic() + timeout
                return child.wait(timeout=timeout) == 0 and time.monotonic() < deadline
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def _copy_reviewer_login(source, target):
    source = source.resolve(strict=True)
    user_home = Path.home().resolve()
    if (source.is_relative_to(user_home) or user_home.is_relative_to(source)
            or not source.is_dir() or source.stat().st_mode & 0o077):
        raise ValueError("reviewer requires a private and dedicated Codex home")
    descriptor = os.open(source / "auth.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as auth:
        info = os.fstat(auth.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > LIMIT:
            raise ValueError("reviewer login must be a private regular file")
        data = auth.read(LIMIT + 1)
    if not data or len(data) > LIMIT:
        raise ValueError("reviewer login has an invalid size")
    descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "wb") as auth:
        auth.write(data)


def _codex_command(binary, model, schema):
    command = [
        binary, "-a", "never", "exec", "--sandbox", "read-only", "--json", "--ephemeral",
        "--skip-git-repo-check", "--strict-config", "--ignore-user-config", "--ignore-rules",
        "--web-search", "disabled", "--no-read-memories", "--no-subagents", "--model", model,
        "--output-schema", schema, "-c", 'cli_auth_credentials_store="file"',
    ]
    for capability in (
        "shell_tool", "unified_exec", "hooks", "plugins", "multi_agent_v2", "request_permissions_tool",
        "apps", "browser_use", "browser_use_external", "in_app_browser", "remote_plugin",
        "skill_mcp_dependency_install", "external_agent_memory_import", "code_mode",
    ):
        command.extend(("--disable", capability))
    command.append("-")
    return command


def _bounded_output(child, timeout):
    deadline = time.monotonic() + timeout
    output = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(child.stdout, selectors.EVENT_READ)
        while selector.select(max(0, deadline - time.monotonic())):
            chunk = os.read(child.stdout.fileno(), 64 * 1024)
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > LIMIT or time.monotonic() >= deadline:
                raise ValueError("review output exceeded its bounds")
        else:
            raise ValueError("review process exceeded its deadline")
    if child.wait(timeout=max(0, deadline - time.monotonic())) != 0 or time.monotonic() >= deadline:
        raise ValueError("review process failed")
    return output


def _unique_keys(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate review output keys")
    return result


def _structured_output(output, field, valid):
    session = None
    value = None
    started = False
    completed = False
    for line in output.splitlines():
        event = json.loads(line, object_pairs_hook=_unique_keys)
        kind = event["type"]
        if session is None:
            if kind != "thread.started" or not SESSION_ID.fullmatch(event["thread_id"]):
                raise ValueError("review did not identify its originating Codex session")
            session = event["thread_id"]
        elif not started:
            if kind != "turn.started":
                raise ValueError("review did not start a new turn")
            started = True
        elif completed:
            raise ValueError("unexpected event after review completion")
        elif kind in ("item.started", "item.updated", "item.completed"):
            item = event["item"]
            if item["type"] == "reasoning":
                continue
            if kind != "item.completed" or item["type"] != "agent_message":
                raise ValueError("unexpected reviewer activity")
            answer = json.loads(item["text"], object_pairs_hook=_unique_keys)
            if value is not None or answer.keys() != {field} or not valid(answer[field]):
                raise ValueError("invalid role result")
            value = answer[field]
        elif kind == "turn.completed":
            completed = True
        else:
            raise ValueError("unexpected review protocol event")
    if not session or not completed or value is None:
        raise ValueError("review process did not complete a decision")
    return value, session


def _run_role(codex, codex_home, model, request, timeout, field, property_schema, valid):
    try:
        binary = _validate_run((codex,), timeout)
        prompt = request.encode()
        if len(prompt) > LIMIT or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", model):
            raise ValueError("unsupported reviewer request")
        with tempfile.TemporaryDirectory(prefix="poteto-noodle-review-") as directory:
            private = Path(directory).resolve()
            home, work = private / "home", private / "review"
            home.mkdir(mode=0o700)
            work.mkdir()
            _copy_reviewer_login(codex_home, home / "auth.json")
            schema = private / "output-schema.json"
            schema.write_text(json.dumps({
                "type": "object", "required": [field], "additionalProperties": False,
                "properties": {field: property_schema},
            }))
            profile = _sandbox_profile(
                (private,), writable=(home,), provider=True,
                files=(binary, binary.parent / "codex-code-mode-host", binary.parent / "codex-exec-server"),
            )
            with tempfile.TemporaryFile() as stdin:
                stdin.write(prompt)
                stdin.seek(0)
                with _isolated_process(
                    _codex_command(binary, model, schema), profile, cwd=work,
                    env={**_env(home, home), "CODEX_HOME": str(home)},
                    stdin=stdin, stdout=subprocess.PIPE,
                ) as child:
                    return _structured_output(_bounded_output(child, timeout), field, valid)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError, subprocess.TimeoutExpired):
        return None, None


def review_candidate(
    codex: Path, codex_home: Path, model: str, request: str, timeout: float
) -> tuple[str, str | None]:
    """Return the decision and runtime session from a fresh Codex subprocess."""
    verdict, session = _run_role(
        codex, codex_home, model, request, timeout,
        "verdict", {"type": "string", "enum": VERDICTS}, VERDICTS.__contains__,
    )
    return verdict if verdict is not None else "undecided", session


def _valid_task(value):
    return (isinstance(value, str) and 1 <= len(value) <= 1000 and bool(value.strip())
            and all(character.isprintable() or character in "\t\n" for character in value))


def plan_task(
    codex: Path, codex_home: Path, model: str, request: str, timeout: float
) -> tuple[str | None, str | None]:
    """Return the plan and runtime session with the same isolation as a reviewer."""
    return _run_role(
        codex, codex_home, model, request, timeout,
        "task", {"type": "string", "minLength": 1, "maxLength": 1000}, _valid_task,
    )
