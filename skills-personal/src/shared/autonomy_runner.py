"""Offline candidate checks for enrolled takurot tasks on macOS."""

from __future__ import annotations

import contextlib
import importlib.metadata
import json
import os
import selectors
import shutil
import signal
import socket
import stat
import subprocess
import sys
import sysconfig
import tempfile
import time
from pathlib import Path


SANDBOX = Path("/usr/bin/sandbox-exec")
APPLE_TOOLS = Path("/Library/Developer/CommandLineTools")
SYSTEM_BIN = (Path("/bin"), Path("/usr/bin"), APPLE_TOOLS / "usr/bin")
SYSTEM_READ = (*SYSTEM_BIN, Path("/System/Library"), Path("/usr/lib"),
               APPLE_TOOLS / "Library/Frameworks", APPLE_TOOLS / "usr/libexec",
               APPLE_TOOLS / "usr/share")
COMMANDS = {
    "python3": APPLE_TOOLS / "usr/bin/python3",
    "bash": Path("/bin/bash"),
    "sh": Path("/bin/sh"),
}
SCRATCH = Path("/private/tmp")
OUTPUT_LIMIT = 1024 * 1024
GATE_DEPENDENCIES = (
    ("PyYAML", "6.0.3", "yaml"),
    ("markdown-it-py", "4.2.0", "markdown_it"),
    ("mdurl", "0.1.2", "mdurl"),
)
BREW_DEPENDENCIES = ("mpdecimal", "openssl@3", "sqlite", "xz", "zstd")

PROBE = """\
import socket
import sys
from pathlib import Path

assert Path('input').read_text() == 'isolation probe'
Path('output').write_text('ready')
(Path.home() / 'settings').write_text('disposable')

outside, port = Path(sys.argv[1]), int(sys.argv[2])
for action in (
    outside.read_bytes,
    lambda: outside.write_text('unexpected write'),
    lambda: socket.create_connection(('127.0.0.1', port), 1),
):
    try:
        action()
    except PermissionError:
        continue
    sys.exit('isolation restriction was not enforced')
"""


class IsolationUnavailable(RuntimeError):
    """The operation could not run within the required host boundary."""


def trusted_binary(path: Path) -> Path:
    resolved = path.resolve(strict=True)
    if not any(directory in resolved.parents for directory in SYSTEM_READ):
        raise IsolationUnavailable("gate executable is outside the trusted system paths")
    for entry in (resolved, *resolved.parents):
        metadata = entry.stat()
        if metadata.st_uid != 0 or metadata.st_mode & stat.S_IWOTH or (
            metadata.st_mode & stat.S_IWGRP and metadata.st_gid != 0
        ):
            raise IsolationUnavailable("gate executable path is writable outside the system group")
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise IsolationUnavailable("gate executable is unavailable")
    return resolved


def validate_snapshot(workspace: Path) -> None:
    if not workspace.is_absolute() or workspace != workspace.resolve(strict=True):
        raise IsolationUnavailable("gate workspace must use its canonical path")
    metadata = workspace.stat()
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid()
            or metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or workspace == Path("/")):
        raise IsolationUnavailable("gate workspace must be an isolated snapshot")

    def abort(error):
        raise error

    for parent, directories, files in os.walk(workspace, onerror=abort):
        for name in (*directories, *files):
            entry = (Path(parent) / name).lstat()
            if name.casefold() == ".git":
                raise IsolationUnavailable("gate snapshot must exclude Git metadata")
            if stat.S_ISREG(entry.st_mode) and entry.st_nlink != 1:
                raise IsolationUnavailable("gate snapshot must exclude hard links")
            if not (stat.S_ISREG(entry.st_mode) or stat.S_ISDIR(entry.st_mode)
                    or stat.S_ISLNK(entry.st_mode)):
                raise IsolationUnavailable("gate snapshot must exclude special files")


def path_filter(kind: str, paths) -> str:
    return " ".join(f"({kind} {json.dumps(str(path), ensure_ascii=False)})" for path in paths)


def launcher_python() -> tuple[Path, tuple[Path, ...]]:
    if sys.version_info < (3, 10):
        raise IsolationUnavailable("repository gates require Homebrew Python 3.10 or newer")
    binary = Path(sys.executable).resolve(strict=True)
    runtime = Path(sys.base_prefix).resolve(strict=True)
    for brew in (Path("/opt/homebrew"), Path("/usr/local")):
        cellar = brew / "Cellar"
        if cellar in runtime.parents and runtime in binary.parents:
            formula, version, *_ = runtime.relative_to(cellar).parts
            if not formula.startswith("python@"):
                break
            aliases = tuple(brew / "opt" / dependency / "lib" for dependency in BREW_DEPENDENCIES)
            aliases = tuple(path for path in aliases if path.is_dir())
            dependencies = tuple(path.resolve(strict=True) for path in aliases)
            for path in (binary, runtime, *dependencies):
                info = path.stat()
                if cellar not in path.parents or info.st_uid not in (0, os.getuid()) or info.st_mode & stat.S_IWOTH:
                    raise IsolationUnavailable("Homebrew Python runtime path is not trusted")
            formula_bin = cellar / formula / version / "bin"
            alias_bin = brew / "opt" / formula / "bin"
            if alias_bin.resolve(strict=True) != formula_bin:
                raise IsolationUnavailable("Homebrew Python alias no longer selects the launcher runtime")
            return binary, (runtime, formula_bin, alias_bin, *dependencies, *aliases)
    raise IsolationUnavailable("repository gates require the launcher's trusted Homebrew Python runtime")


def profile(workspace: Path, scratch: Path, runtime_paths: tuple[Path, ...]) -> str:
    write = (workspace, scratch)
    runtime = (*SYSTEM_READ, *runtime_paths)
    system = (*runtime, *write)
    metadata = {parent for path in system for parent in path.parents} - {Path("/")}
    if runtime_paths:
        metadata.update((Path("/opt/homebrew/opt"), Path("/usr/local/opt")))
    device_paths = ("/", "/dev/null", "/dev/random", "/dev/urandom")
    return f"""\
(version 1)
(deny default)
(allow process-fork)
(allow process-exec {path_filter("subpath", system)})
(allow file-map-executable {path_filter("subpath", system)})
(allow sysctl-read)
(allow file-read-metadata {path_filter("literal", sorted(metadata))} (literal "/dev"))
(allow file-read* {path_filter("subpath", system)} {path_filter("literal", device_paths)})
(allow file-write* {path_filter("subpath", write)} (literal "/dev/null"))
(deny syscall-unix (syscall-number 82 147))
(deny network*)
"""


def provision_gate_dependencies(workspace: Path, scratch: Path) -> Path:
    purelib = Path(sysconfig.get_path("purelib")).resolve()
    if purelib == workspace or workspace in purelib.parents:
        raise IsolationUnavailable("gate dependencies must come from the trusted launcher Python")
    target = scratch / "dependencies"
    for name, version, package in GATE_DEPENDENCIES:
        distributions = list(importlib.metadata.distributions(name=name, path=[str(purelib)]))
        if len(distributions) != 1 or distributions[0].version != version:
            raise IsolationUnavailable(f"launcher Python requires {name} {version}")
        source = purelib / package
        if source.is_symlink() or not (source / "__init__.py").is_file():
            raise IsolationUnavailable(f"launcher {name} package is unavailable")
        for filename in source.rglob("*.py"):
            if not stat.S_ISREG(filename.lstat().st_mode):
                raise IsolationUnavailable(f"launcher {name} package contains a non-regular source")
            destination = target / package / filename.relative_to(source)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(filename, destination)
    return target


def bounded_output(process: subprocess.Popen, timeout: float) -> tuple[str, str]:
    streams = {process.stdout: bytearray(), process.stderr: bytearray()}
    deadline = time.monotonic() + timeout
    with selectors.DefaultSelector() as poller:
        for stream in streams:
            poller.register(stream, selectors.EVENT_READ)
        while poller.get_map():
            remaining = deadline - time.monotonic()
            ready = poller.select(max(0, remaining))
            if remaining <= 0 or not ready:
                raise IsolationUnavailable("isolated gate exceeded its time limit")
            for key, _ in ready:
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    poller.unregister(key.fileobj)
                    continue
                output = streams[key.fileobj]
                output.extend(chunk)
                if len(output) > OUTPUT_LIMIT:
                    raise IsolationUnavailable("isolated gate exceeded its output limit")
    process.wait(timeout=max(0, deadline - time.monotonic()))
    stdout, stderr = (value.decode("utf-8", errors="replace") for value in streams.values())
    return stdout, stderr


class Runner:
    def __init__(self, timeout: float = 120, *, pyyaml: bool = False):
        self.timeout = timeout
        self.pyyaml = pyyaml

    def available(self) -> bool:
        try:
            self.require_available()
        except IsolationUnavailable:
            return False
        return True

    def require_available(self) -> None:
        if sys.platform != "darwin":
            raise IsolationUnavailable("macOS sandbox-exec is required")
        try:
            trusted_binary(SANDBOX)
            for path in COMMANDS.values():
                trusted_binary(path)
            if self.pyyaml:
                launcher_python()
        except OSError as error:
            raise IsolationUnavailable("macOS sandbox-exec and Apple Command Line Tools are required") from error

    def probe(self) -> None:
        self.require_available()
        try:
            with tempfile.TemporaryDirectory(dir=SCRATCH, prefix="takurot-probe-") as directory:
                root = Path(directory)
                workspace = root / "candidate"
                workspace.mkdir(mode=0o700)
                (workspace / "input").write_text("isolation probe")
                outside = root / "credential-fixture"
                outside.write_text("host-only fixture")
                with socket.socket() as server:
                    server.bind(("127.0.0.1", 0))
                    server.listen()
                    address = server.getsockname()
                    with socket.create_connection(address, 1):
                        connection, _ = server.accept()
                        connection.close()
                    check = "import ssl, sqlite3, yaml\n" + PROBE if self.pyyaml else PROBE
                    result = self.run(workspace, ["python3", "-c", check, str(outside), str(address[1])])
                if result.returncode or not (workspace / "output").is_file():
                    raise IsolationUnavailable("the macOS runner failed its active isolation probe")
        except OSError as error:
            raise IsolationUnavailable("could not provision the active isolation probe") from error

    def run(self, workspace: Path, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.require_available()
        if not argv or any(not isinstance(arg, str) or "\0" in arg for arg in argv):
            raise IsolationUnavailable("gate command must be an argument list")
        if argv[0] not in COMMANDS:
            raise IsolationUnavailable("gate command must use python3, bash, or sh")
        try:
            validate_snapshot(workspace)
            binary = trusted_binary(COMMANDS[argv[0]])
            runtime_paths = ()
            python_bin = ()
            if self.pyyaml:
                python, runtime_paths = launcher_python()
                python_bin = (python.parent,)
                if argv[0] == "python3":
                    binary = python
            with tempfile.TemporaryDirectory(dir=SCRATCH, prefix="takurot-gate-") as directory:
                scratch = Path(directory)
                home, config, cache, temp = (scratch / name for name in ("home", "config", "cache", "tmp"))
                for path in (home, config, cache, temp):
                    path.mkdir(mode=0o700)
                env = {
                    "HOME": str(home), "XDG_CONFIG_HOME": str(config), "XDG_CACHE_HOME": str(cache),
                    "TMPDIR": str(temp), "LANG": "C",
                    "PATH": os.pathsep.join(map(str, (*python_bin, *reversed(SYSTEM_BIN)))),
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
                    "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
                    "TAKUROT_OFFLINE_GATE": "1",
                }
                if self.pyyaml:
                    env["PYTHONPATH"] = str(provision_gate_dependencies(workspace, scratch))
                command = [str(SANDBOX), "-p", profile(workspace, scratch, runtime_paths),
                           str(binary), *argv[1:]]
                with subprocess.Popen(
                    command, cwd=workspace, env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                ) as process:
                    try:
                        stdout, stderr = bounded_output(process, self.timeout)
                    finally:
                        with contextlib.suppress(ProcessLookupError):
                            os.killpg(process.pid, signal.SIGKILL)
                return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
        except subprocess.TimeoutExpired as error:
            raise IsolationUnavailable("isolated gate exceeded its time limit") from error
        except (OSError, ValueError) as error:
            raise IsolationUnavailable("isolated gate could not start") from error
