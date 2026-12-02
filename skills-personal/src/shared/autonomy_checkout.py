"""Git operations on a broker-owned task repository and disposable snapshots."""

from __future__ import annotations

import base64
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
import unicodedata


REMOTE = "https://github.com/takurot/poteto-skills.git"
BASE_REF = "refs/heads/main"
FETCHED_BASE = "refs/takurot/base"
_CONFIG = b"[core]\n\trepositoryformatversion = 0\n\tbare = false\n\tfilemode = true\n"
_OID = re.compile(r"[0-9a-f]{40}")
_BRANCH = re.compile(r"issue/[1-9][0-9]*-[a-z0-9]+(?:-[a-z0-9]+)*")
_REGULAR_MODES = {"100644", "100755"}
_PR_CONTROL_PATHS = (".github", "docs/workflow.md")


class CheckoutError(Exception):
    pass


class PushUncertain(CheckoutError):
    pass


def _oid(value: str) -> str:
    if not _OID.fullmatch(value):
        raise CheckoutError("expected a full Git object ID")
    return value


def _task_ref(branch: str) -> str:
    if not _BRANCH.fullmatch(branch):
        raise CheckoutError("expected a dedicated issue branch")
    return f"refs/heads/{branch}"


def _path(value: str) -> tuple[str, ...]:
    path = PurePosixPath(value)
    parts = tuple(unicodedata.normalize("NFKC", p).casefold() for p in path.parts)
    if (not parts or path.is_absolute() or str(path) != value or
            any(c == "\\" or unicodedata.category(c) in {"Cc", "Cf"} for c in value) or
            any(p in {".", "..", ".git"} or "/" in p or p.endswith((" ", ".")) for p in parts)):
        raise CheckoutError("unsafe Git tree path")
    return parts


class Checkout:
    def __init__(self, path: Path, *, git="/usr/bin/git", remote=REMOTE, token: str | None = None):
        self.path = path
        self.git_dir = path / ".git"
        self.git = git
        self.remote = remote
        self.token = token
        if remote != REMOTE and not (Path(remote).is_absolute() and Path(remote).is_dir()):
            raise CheckoutError("unsupported Git remote")

    def _environment(self, *, index: Path | None = None, network: bool = False) -> dict[str, str]:
        env = {
            "PATH": "/usr/bin:/bin", "HOME": "/dev/null", "XDG_CONFIG_HOME": "/dev/null",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0", "GIT_AUTHOR_NAME": "Takurot mode",
            "GIT_AUTHOR_EMAIL": "takurot-mode@users.noreply.github.com",
            "GIT_COMMITTER_NAME": "Takurot mode",
            "GIT_COMMITTER_EMAIL": "takurot-mode@users.noreply.github.com",
        }
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        if network and self.remote == REMOTE and self.token:
            auth = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
            env.update({
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.https://github.com/.extraHeader",
                "GIT_CONFIG_VALUE_0": f"Authorization: Basic {auth}",
            })
        return env

    def initialize(self) -> None:
        if self.path.resolve() != self.path or not self.path.is_absolute():
            raise CheckoutError("task checkout path must be absolute and canonical")
        try:
            self.path.mkdir(mode=0o700)
            result = subprocess.run(
                [self.git, "init", "--template=", "--object-format=sha1", "--initial-branch=main"],
                cwd=self.path, env=self._environment(), capture_output=True, timeout=30,
            )
            if result.returncode:
                raise CheckoutError("could not initialize task checkout")
            (self.git_dir / "config").write_bytes(_CONFIG)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CheckoutError("could not initialize task checkout") from error

    def identity(self) -> tuple[int, int, int, int]:
        try:
            if self.path.resolve() != self.path or self.git_dir.is_symlink():
                raise CheckoutError("task checkout path or Git directory was redirected")
            checkout = self.path.stat()
            metadata = self.git_dir.stat()
            if (not stat.S_ISDIR(checkout.st_mode) or not stat.S_ISDIR(metadata.st_mode)
                    or checkout.st_uid != os.getuid() or metadata.st_uid != os.getuid()
                    or checkout.st_mode & 0o077):
                raise CheckoutError("task checkout must be private and owned by the current user")
            config = self.git_dir / "config"
            prohibited = ("config.worktree", "commondir", "objects/info/alternates",
                          "objects/info/http-alternates", "info/attributes", "shallow")
            if (config.is_symlink() or not config.is_file() or config.read_bytes() != _CONFIG
                    or any(os.path.lexists(self.git_dir / p) for p in prohibited)):
                raise CheckoutError("task Git configuration or object store changed")
            return checkout.st_dev, checkout.st_ino, metadata.st_dev, metadata.st_ino
        except OSError as error:
            raise CheckoutError("task checkout is unavailable") from error

    def _command(self, *args: str) -> list[str]:
        return [
            self.git, "--no-replace-objects", f"--git-dir={self.git_dir}",
            f"--work-tree={self.path}", "-c", "core.hooksPath=/dev/null",
            "-c", "core.attributesFile=/dev/null", "-c", "core.fsmonitor=false",
            "-c", "core.protectHFS=true", "-c", "core.protectNTFS=true",
            "-c", "credential.helper=", "-c", "protocol.allow=never",
            "-c", f"protocol.{('https' if self.remote == REMOTE else 'file')}.allow=always",
            "-c", "http.followRedirects=false", *args,
        ]

    def _run(self, *args: str, index: Path | None = None, data: bytes | None = None,
             network: bool = False, valid_codes: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
        self.identity()
        try:
            result = subprocess.run(
                self._command(*args), cwd=self.path, env=self._environment(index=index, network=network),
                input=data, capture_output=True, timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CheckoutError(f"Git {args[0]} unavailable") from error
        if result.returncode not in valid_codes:
            raise CheckoutError(f"Git {args[0]} failed")
        return result

    def _text(self, *args: str, **kwargs) -> str:
        try:
            return self._run(*args, **kwargs).stdout.decode().strip()
        except UnicodeDecodeError as error:
            raise CheckoutError("Git returned invalid text") from error

    def fetch_base(self, expected_sha: str) -> None:
        _oid(expected_sha)
        self._run("fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                  self.remote, f"+{BASE_REF}:{FETCHED_BASE}", network=True)
        if self._text("rev-parse", "--verify", f"{FETCHED_BASE}^{{commit}}") != expected_sha:
            raise CheckoutError("fetched base differs from the authenticated provider observation")

    def is_ancestor(self, older: str, newer: str) -> bool:
        return self._run("merge-base", "--is-ancestor", _oid(older), _oid(newer),
                         valid_codes=(0, 1)).returncode == 0

    def workflow_blob(self, commit: str) -> str:
        line = self._text("ls-tree", _oid(commit), "--", "docs/WORKFLOW.md")
        metadata, _, name = line.partition("\t")
        fields = metadata.split()
        if name != "docs/WORKFLOW.md" or fields[:2] != ["100644", "blob"] or len(fields) != 3:
            raise CheckoutError("base lacks a regular docs/WORKFLOW.md blob")
        return _oid(fields[2])

    def start(self, base: str, branch: str) -> None:
        ref = _task_ref(branch)
        self._run("update-ref", ref, _oid(base), "0" * 40)
        self._run("symbolic-ref", "HEAD", ref)
        self._run("read-tree", base)

    def branch(self) -> str:
        ref = self._text("symbolic-ref", "HEAD")
        branch = ref.removeprefix("refs/heads/")
        if _task_ref(branch) != ref:
            raise CheckoutError("task checkout branch changed")
        return branch

    def head(self) -> str:
        return _oid(self._text("rev-parse", "--verify", "HEAD^{commit}"))

    def candidate_tree(self) -> str:
        return _oid(self._text("write-tree"))

    def tree(self, commit: str) -> str:
        return _oid(self._text("rev-parse", "--verify", f"{_oid(commit)}^{{tree}}"))

    def _tree_entries(self, tree: str) -> dict[str, tuple[str, str]]:
        entries = {}
        aliases = {}
        files = set()
        data = self._run("ls-tree", "-rz", "--full-tree", _oid(tree)).stdout
        try:
            for line in data.split(b"\0")[:-1]:
                metadata, name = line.split(b"\t", 1)
                path = name.decode()
                alias = _path(path)
                mode, kind, oid = metadata.decode().split()
                if alias in files or mode not in _REGULAR_MODES or kind != "blob":
                    raise CheckoutError("task tree contains unsupported or aliased entries")
                spelling = PurePosixPath(path).parts
                for i in range(1, len(alias) + 1):
                    if aliases.setdefault(alias[:i], spelling[:i]) != spelling[:i]:
                        raise CheckoutError("task tree contains aliased directories")
                files.add(alias)
                entries[path] = (mode, _oid(oid))
        except (UnicodeDecodeError, ValueError) as error:
            raise CheckoutError("Git returned an invalid tree") from error
        if any(alias[:i] in files for alias in files for i in range(1, len(alias))):
            raise CheckoutError("task tree contains aliased file and directory paths")
        return entries

    def files(self, commit: str | None = None) -> list[str]:
        return list(self._tree_entries(commit if commit is not None else self.candidate_tree()))

    def read(self, path: str, commit: str | None = None) -> str:
        _path(path)
        tree = self.candidate_tree() if commit is None else _oid(commit)
        entries = self._tree_entries(tree)
        if path not in entries:
            raise CheckoutError("path is absent from task tree")
        try:
            return self._run("cat-file", "blob", entries[path][1]).stdout.decode()
        except UnicodeDecodeError as error:
            raise CheckoutError("path does not contain UTF-8 text") from error

    def apply(self, patch: str, *, publication: bool, protected: tuple[str, ...] = ()) -> None:
        before = self.candidate_tree()
        controls = tuple(_path(path) for path in (*_PR_CONTROL_PATHS, *protected))
        live_index = self.git_dir / "index"
        if not live_index.is_file() or live_index.is_symlink():
            raise CheckoutError("task index changed")
        with TemporaryDirectory(dir=self.git_dir, prefix="takurot-patch-") as staging:
            index = Path(staging) / "index"
            shutil.copyfile(live_index, index)
            self._run("apply", "--cached", "--whitespace=error", "-", index=index, data=patch.encode())
            after = self._text("write-tree", index=index)
            self._tree_entries(after)
            if publication:
                changed = self._run("diff-tree", "-r", "-z", "--name-only", "--no-renames",
                                    before, after).stdout
                for path in changed.decode().split("\0")[:-1]:
                    parts = _path(path)
                    if any(parts[:len(prefix)] == prefix for prefix in controls):
                        raise CheckoutError("publication targets a protected control path")
            if self.candidate_tree() != before:
                raise CheckoutError("task index changed during patch validation")
            index.replace(live_index)

    def commit(self, message: str) -> str:
        head = self.head()
        tree = self.candidate_tree()
        if self.tree(head) == tree:
            raise CheckoutError("no staged change to commit")
        self._run("diff", "--cached", "--check", head)
        revision = _oid(self._text("commit-tree", tree, "-p", head, data=(message + "\n").encode()))
        self._run("update-ref", _task_ref(self.branch()), revision, head)
        return revision

    def snapshot(self, destination: Path, commit: str | None = None) -> Path:
        entries = self._tree_entries(commit if commit is not None else self.candidate_tree())
        if destination.resolve() != destination or destination == self.path or self.path in destination.parents:
            raise CheckoutError("snapshot must be separate from the task checkout")
        try:
            destination.mkdir(mode=0o700)
            with subprocess.Popen(
                self._command("cat-file", "--batch"), cwd=self.path, env=self._environment(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            ) as process:
                try:
                    for name, (mode, oid) in entries.items():
                        process.stdin.write((oid + "\n").encode())
                        process.stdin.flush()
                        identifier, kind, length = process.stdout.readline().split()
                        if identifier.decode() != oid or kind != b"blob":
                            raise CheckoutError("snapshot object is not the expected blob")
                        remainder = int(length)
                        target = destination / name
                        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                        with target.open("xb") as output:
                            while remainder:
                                data = process.stdout.read(min(remainder, 65536))
                                if not data:
                                    raise CheckoutError("snapshot object was truncated")
                                output.write(data)
                                remainder -= len(data)
                        if process.stdout.read(1) != b"\n":
                            raise CheckoutError("snapshot object was truncated")
                        if mode == "100755":
                            target.chmod(0o700)
                finally:
                    process.stdin.close()
                    process.stdout.close()
                if process.wait(timeout=30):
                    raise CheckoutError("could not snapshot task tree")
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            raise CheckoutError("could not snapshot task tree") from error
        return destination

    def push(self, branch: str, commit: str, expected_previous: str | None) -> None:
        ref = _task_ref(branch)
        _oid(commit)
        if self.branch() != branch or self.head() != commit:
            raise CheckoutError("publication must use the task's exact current commit")
        if expected_previous is not None and (
                expected_previous == commit or not self.is_ancestor(expected_previous, commit)):
            raise CheckoutError("publication would not fast-forward the remote branch")
        if self.remote == REMOTE and not self.token:
            raise CheckoutError("publishing requires authenticated host Git credentials")
        try:
            self._run("push", "--no-verify", f"--force-with-lease={ref}:{expected_previous or ''}",
                      self.remote, f"{commit}:{ref}", network=True)
        except CheckoutError as error:
            raise PushUncertain("push result needs reconciliation against the remote task ref") from error
