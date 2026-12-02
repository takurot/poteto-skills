"""Test the enrolled task boundary through its host-owned state and tools."""

import importlib
from pathlib import Path
import sys
import tempfile
import unittest

SHARED = Path(__file__).resolve().parents[1] / "skills-personal/src/shared"
sys.path.insert(0, str(SHARED))
try:
    autonomy = importlib.import_module("autonomy")
finally:
    sys.path.remove(str(SHARED))


class StateTests(unittest.TestCase):
    def test_status_leaves_missing_state_uncreated(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = autonomy.State(Path(tmp) / "state")
            self.assertEqual(state.read("enrollment"), None)
            self.assertFalse(state.root.exists())

    def test_read_rejects_symlink_and_untrusted_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp).resolve()
            state = autonomy.State(directory / "state")
            with state.locked():
                state.write("enrollment", {"generation": "original"})
            record = state.root / "enrollment.json"
            record.chmod(0o644)
            with self.assertRaises(autonomy.Blocked):
                state.read("enrollment")
            record.unlink()
            record.symlink_to(directory / "foreign")
            with self.assertRaises(autonomy.Blocked):
                state.read("enrollment")

    def test_local_tools_have_no_remote_publication(self):
        self.assertEqual(
            {"context", "list_files", "read_file", "apply_patch", "verify", "commit"},
            {tool["name"] for tool in autonomy.tools("local")},
        )
        self.assertEqual(
            {"publish", "ci_status"},
            {tool["name"] for tool in autonomy.tools("pr")}
            - {tool["name"] for tool in autonomy.tools("local")},
        )


if __name__ == "__main__":
    unittest.main()
