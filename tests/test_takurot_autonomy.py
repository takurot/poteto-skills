"""Test the enrolled task boundary through its host-owned state and tools."""

import importlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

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


class ReadFileTests(unittest.TestCase):
    def setUp(self):
        self.checkout = MagicMock()
        self.broker = autonomy.Broker(MagicMock(), None, None)
        self.broker._task = MagicMock(return_value=(
            {"delivery": "local", "base": "approved"}, None, self.checkout, None, None))

    def read(self, path="file.txt", **extra):
        return self.broker.dispatch("id", "read_file", {"path": path, **extra})

    def test_boundary_and_offset_schema(self):
        schema = next(t["inputSchema"] for t in autonomy.tools("local") if t["name"] == "read_file")
        self.assertEqual(schema["required"], ["path"])
        self.assertEqual(schema["properties"]["offset"], {"type": "integer", "minimum": 0})
        text = "a" * 60000
        self.checkout.read.return_value = text
        self.assertEqual(self.read(), {"text": text, "eof": True})
        self.checkout.read.assert_called_once_with("file.txt", None)
        self.assertEqual(self.read(offset=len(text)), {"text": "", "eof": True})

    def test_unicode_pages_use_approved_workflow(self):
        path = "docs/WORKFLOW.md"
        text = "日本🌊" * 40001
        self.checkout.read.return_value = text
        pages = [self.read(path), self.read(path, offset=60000), self.read(path, offset=120000)]
        self.assertEqual([p.get("next_offset") for p in pages], [60000, 120000, None])
        self.assertEqual([p["eof"] for p in pages], [False, False, True])
        self.assertEqual("".join(p["text"] for p in pages), text)
        self.assertEqual([call.args for call in self.checkout.read.call_args_list], [(path, "approved")] * 3)

    def test_reject_invalid_offsets(self):
        self.checkout.read.return_value = "x"
        for value in (-1, True, None, 0.0, "1", 2):
            with self.subTest(value=value), self.assertRaises(autonomy.Blocked):
                self.read(offset=value)
        with self.assertRaises(autonomy.Blocked):
            self.read(limit=1)


if __name__ == "__main__":
    unittest.main()
