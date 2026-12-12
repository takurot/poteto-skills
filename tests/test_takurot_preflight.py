"""Read-only PR diagnostics against synthetic provider and pinned workflows."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

from tests.test_takurot_autonomy_ci import ALLOWED, Tree, WORKFLOW
from tests.test_takurot_autonomy_github import BASE, HEAD, GitHubFixture, REPOSITORY_ID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills-personal/src/shared"))
from autonomy import Broker, State, ci_source
from autonomy_github import GitHub, GitHubError, REPOSITORY


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.fixture = GitHubFixture()
        self.provider = GitHub(REPOSITORY, transport=self.fixture)
        self.tree = Tree({WORKFLOW: ALLOWED})
        self.tree.initialize = Mock()
        self.tree.fetch_base = Mock()
        self.tree.workflow_blob = Mock(return_value=HEAD)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "private"
        self.state = State(self.root)
        self.runner = Mock()
        self.broker = Broker(self.state, self.provider, self.runner, checkout=lambda _: self.tree)

    def check(self, expected):
        with self.state.locked():
            self.state.write("enrollment", {
                "repository_id": REPOSITORY_ID, "tip": BASE, "workflow": HEAD,
                "status": "active", "ci_source": ci_source(self.tree, BASE),
            })
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        result = self.broker.preflight()
        self.assertEqual(result["status"], expected, result)
        self.assertEqual({p.name: p.read_bytes() for p in self.root.iterdir()}, before)
        self.assertEqual(self.fixture.posts, [])
        self.assertEqual(self.runner.mock_calls, [])
        return result

    def test_supported_and_rechecked_at_publication(self):
        self.assertEqual(self.check("eligible")["base"], BASE)
        self.tree.fetch_base.assert_called_once_with(BASE)
        self.fixture.required = []
        with self.assertRaises(GitHubError):
            self.broker._publication_policy({"head": BASE}, self.state.read("enrollment"), self.tree, BASE)

    def test_unsupported_workflow(self):
        self.tree.content[WORKFLOW] = ALLOWED.replace("permissions: {}", "permissions: {contents: read}")
        self.assertIn("permissions", self.check("incompatible")["reason"])

    def test_missing_required_checks(self):
        self.fixture.required = []
        self.assertIn("required CI checks", self.check("incompatible")["reason"])

    def test_inaccessible_rules_hide_provider_details(self):
        def denied(method, path, params, body):
            if path.endswith("rules/branches/main"):
                raise GitHubError("private fixture detail")
            return self.fixture(method, path, params, body)
        self.provider._request = denied
        result = self.check("unknown")
        self.assertNotIn("private fixture detail", str(result))
        self.assertIn("policy", result["reason"])

    def test_base_drift(self):
        self.provider.base_tip = Mock(side_effect=[BASE, HEAD])
        self.assertIn("changed", self.check("unknown")["reason"])

    def test_identity_change_does_not_suspend(self):
        self.fixture.repository_id += 1
        self.assertIn("identity", self.check("incompatible")["reason"])

    def test_cli_uses_authenticated_provider_only_for_opt_in(self):
        import io
        import json
        from unittest.mock import patch
        import autonomy

        with patch.object(autonomy, "ROOT", self.root), patch("autonomy_github.GitHub") as factory:
            with patch.object(sys, "argv", ["runtime", "status"]), patch("sys.stdout", new_callable=io.StringIO) as out:
                autonomy.main()
                self.assertEqual(json.loads(out.getvalue())["provider_access"], "unknown")
                factory.assert_not_called()
            factory.side_effect = GitHubError("secret authentication detail")
            with patch.object(sys, "argv", ["runtime", "preflight"]), patch("sys.stdout", new_callable=io.StringIO) as out:
                with self.assertRaises(SystemExit) as exit_status:
                    autonomy.main()
                self.assertEqual(exit_status.exception.code, 1)
                self.assertEqual(json.loads(out.getvalue())["status"], "unknown")
                self.assertNotIn("secret", out.getvalue())
        self.assertFalse(self.root.exists())

    def test_wrong_yaml_version_is_unknown(self):
        from unittest.mock import patch
        import autonomy_ci
        with patch.object(autonomy_ci.yaml, "__version__", "6.0.2"):
            self.assertIn("PyYAML 6.0.3", self.check("unknown")["reason"])

    def test_missing_yaml_is_unknown(self):
        from unittest.mock import patch
        with patch.dict(sys.modules, {"yaml": None}):
            sys.modules.pop("autonomy_ci", None)
            self.assertIn("PyYAML 6.0.3", self.check("unknown")["reason"])
