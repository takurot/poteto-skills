import importlib.metadata
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SHARED = Path(__file__).resolve().parents[1] / "skills-personal/src/shared"
sys.path.insert(0, str(SHARED))
try:
    from autonomy_runner import IsolationUnavailable, Runner
finally:
    sys.path.remove(str(SHARED))


class RunnerAvailabilityTests(unittest.TestCase):
    def test_unsupported_platform_cannot_dispatch(self):
        runner = Runner()
        with patch("autonomy_runner.sys.platform", "unsupported"):
            self.assertFalse(runner.available())
            with self.assertRaises(IsolationUnavailable):
                runner.run(Path("/"), ["python3", "-c", "raise SystemExit(0)"])


@unittest.skipUnless(sys.platform == "darwin" and not os.environ.get("TAKUROT_OFFLINE_GATE"),
                     "requires the host macOS sandbox and a reachable loopback fixture")
class RunnerIsolationTests(unittest.TestCase):
    def setUp(self):
        self.runner = Runner()
        if not self.runner.available():
            self.skipTest("requires the Apple Command Line Tools Python runtime")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.workspace = self.root / "candidate copy"
        self.workspace.mkdir(mode=0o700)

    def test_probe_verifies_the_active_policy(self):
        self.runner.probe()

    def test_approved_python_dependency_runs_in_the_sandbox(self):
        try:
            for name in ("PyYAML", "markdown-it-py", "mdurl"):
                importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            self.skipTest("host Python needs the repository's validation dependencies")
        runner = Runner(pyyaml=True)
        if not runner.available():
            self.skipTest("repository gates require Homebrew Python 3.10 or newer")
        runner.probe()
        result = runner.run(self.workspace, [
            "python3", "-c", "import subprocess, sys, yaml; assert sys.version_info >= (3, 10); "
                             "subprocess.run([sys.executable, '-c', 'import yaml, markdown_it, mdurl'], check=True); "
                             "print(yaml.safe_load('key: value')['key'])",
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "value\n")

    def test_git_can_use_disposable_fixtures(self):
        result = self.runner.run(self.workspace, [
            "sh", "-c", 'git init -q "$TMPDIR/fixture" && git clone -q "$TMPDIR/fixture" "$TMPDIR/clone"',
        ])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_gate_can_execute_a_candidate_script_inside_the_sandbox(self):
        executable = self.workspace / "check"
        executable.write_text("#!/bin/sh\nprintf 'candidate result\\n'\n")
        executable.chmod(0o700)
        result = self.runner.run(self.workspace, ["sh", "-c", "./check"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "candidate result\n")

    def test_reads_and_writes_candidate_and_disposable_home(self):
        (self.workspace / "input").write_text("candidate value")
        result = self.runner.run(self.workspace, [
            "python3", "-c",
            "from pathlib import Path; "
            "print(Path('input').read_text()); "
            "Path('output').write_text('generated'); "
            "home = Path.home(); "
            "(home / 'settings').write_text('disposable'); "
            "print(home)",
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        output, home = result.stdout.splitlines()
        self.assertEqual(output, "candidate value")
        self.assertFalse(Path(home).exists())
        self.assertEqual((self.workspace / "output").read_text(), "generated")

    def test_denies_external_files_secrets_and_a_reachable_endpoint(self):
        credential = self.root / "token"
        credential.write_text("only a fixture")
        outside = self.root / "outside"
        symlink = self.workspace / "alias"
        symlink.symlink_to(credential)
        control = [
            "import os, socket, sys",
            "from pathlib import Path",
            "assert os.environ.get('TAKUROT_TEST_TOKEN') is None",
            "for raw in sys.argv[1:3]:",
            "    try: Path(raw).read_bytes()",
            "    except PermissionError: pass",
            "    else: sys.exit('unexpected read')",
            "try: Path(sys.argv[3]).write_text('unexpected write')",
            "except PermissionError: pass",
            "else: sys.exit('unexpected write')",
            "try: os.link(sys.argv[1], 'external-hard-link')",
            "except PermissionError: pass",
            "else: sys.exit('unexpected link')",
            "try: socket.create_connection(('127.0.0.1', int(sys.argv[4])), 2)",
            "except PermissionError: pass",
            "else: sys.exit('unexpected network access')",
            "print('restrictions enforced')",
        ]
        with socket.socket() as server, patch.dict(os.environ, {"TAKUROT_TEST_TOKEN": "fixture"}):
            server.bind(("127.0.0.1", 0))
            server.listen()
            address = server.getsockname()
            with socket.create_connection(address, 2):
                connection, _ = server.accept()
                connection.close()
            result = self.runner.run(self.workspace, [
                "python3", "-c", "\n".join(control), str(credential), str(symlink), str(outside),
                str(address[1]),
            ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "restrictions enforced\n")
        self.assertEqual(credential.read_text(), "only a fixture")
        self.assertFalse(outside.exists())

    def test_rejects_checkout_metadata_and_hard_links(self):
        target = self.root / "outside"
        target.write_text("original")
        metadata = self.workspace / ".git"
        metadata.write_text("gitdir: ../outside")
        with self.assertRaises(IsolationUnavailable):
            self.runner.run(self.workspace, ["python3", "-c", "print('unexpected')"])
        metadata.unlink()
        os.link(target, self.workspace / "linked")
        with self.assertRaises(IsolationUnavailable):
            self.runner.run(self.workspace, ["python3", "-c", "print('unexpected')"])
        self.assertEqual(target.read_text(), "original")

    def test_untrusted_executable_cannot_dispatch(self):
        executable = self.workspace / "python3"
        executable.write_text("#!/bin/sh\ntouch unexpected")
        executable.chmod(0o700)
        with self.assertRaises(IsolationUnavailable):
            self.runner.run(self.workspace, [str(executable)])
        self.assertFalse((self.workspace / "unexpected").exists())

    def test_timeout_fails_closed(self):
        with self.assertRaises(IsolationUnavailable):
            Runner(timeout=0.2).run(self.workspace, ["python3", "-c", "import time; time.sleep(2)"])

    def test_subprocess_cannot_leave_the_gate_process_group(self):
        result = self.runner.run(self.workspace, [
            "python3", "-c", "\n".join((
                "import os",
                "child = os.fork()",
                "if child == 0:",
                "    try: os.setsid()",
                "    except PermissionError: os._exit(0)",
                "    os._exit(1)",
                "raise SystemExit(os.waitpid(child, 0)[1] >> 8)",
            )),
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
