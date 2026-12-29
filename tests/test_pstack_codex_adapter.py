import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = "references/codex-adapter.md"


class PstackCodexAdapterTests(unittest.TestCase):
    def pstack_names(self) -> list[str]:
        manifest = json.loads((ROOT / "skills" / "manifest.json").read_text())
        return [s["name"] for s in manifest["skills"] if s["plugin"] == "pstack"]

    def test_every_codex_pstack_skill_bundles_and_points_to_adapter(self) -> None:
        names = self.pstack_names()
        self.assertIn("poteto-mode", names)
        source = (ROOT / "scripts" / "adapters" / "pstack-codex.md").read_text()
        for name in names:
            with self.subTest(name=name):
                root = ROOT / "skills" / "codex" / name
                self.assertEqual((root / ADAPTER).read_text(), source)
                self.assertIn(f"`{ADAPTER}`", (root / "SKILL.md").read_text())

    def test_claude_and_other_plugins_do_not_get_the_codex_adapter(self) -> None:
        for name in self.pstack_names():
            with self.subTest(name=name):
                root = ROOT / "skills" / "claude-code" / "skills" / name
                self.assertFalse((root / ADAPTER).exists())
        other = next(
            s["name"]
            for s in json.loads((ROOT / "skills" / "manifest.json").read_text())["skills"]
            if s["plugin"] != "pstack"
        )
        self.assertFalse((ROOT / "skills" / "codex" / other / ADAPTER).exists())

    def test_adapter_maps_cursor_controls_to_verified_codex_tools(self) -> None:
        text = (ROOT / "scripts" / "adapters" / "pstack-codex.md").read_text()
        for needle in (
            "spawn_agent",
            "wait_agent",
            "close_agent",
            "send_message",
            "update_plan",
            "request_user_input",
            "~/.codex/pstack-models.md",
            "$CODEX_THREAD_ID",
            "Skipped in Codex:",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        self.assertNotIn("Claude", text)

    def test_adapter_matches_the_checked_codex_tool_surface(self) -> None:
        text = (ROOT / "scripts" / "adapters" / "pstack-codex.md").read_text()
        for needle in (
            "task_name",
            'fork_turns: "none"',
            "followup_task",
            "`timeout_ms`",
            "$<plugin>:<name>",
            "0.169.0",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        for removed in ('agent_type: "poteto-agent"', "Call `close_agent`"):
            with self.subTest(removed=removed):
                self.assertNotIn(removed, text)
        resume_row = next(line for line in text.splitlines() if line.startswith("| `resume` |"))
        self.assertIn("followup_task", resume_row)

    def test_poteto_agent_definition_resolves_codex_skill_roots(self) -> None:
        text = (
            ROOT / "skills" / "codex" / "poteto-mode" / "references" / "cursor-agents" / "poteto-agent.md"
        ).read_text()
        self.assertNotIn("~/.cursor/plugins/", text)
        self.assertIn(".agents/skills/poteto-mode/SKILL.md", text)
        self.assertIn("~/.codex/skills/poteto-mode/SKILL.md", text)
        self.assertIn("`principles.md` beside that file", text)
        adapter = (ROOT / "skills" / "codex" / "poteto-mode" / ADAPTER).read_text()
        self.assertIn("give `poteto-agent` the absolute path to `<skills>/poteto-mode/SKILL.md`", adapter)

    def test_poteto_entrypoint_fits_codex_and_loads_principles(self) -> None:
        codex = ROOT / "skills" / "codex" / "poteto-mode"
        plugin = ROOT / "skills" / "codex-plugins" / "pstack" / "skills" / "poteto-mode"
        claude = ROOT / "skills" / "claude-code" / "skills" / "poteto-mode"
        for root in (codex, plugin):
            with self.subTest(root=root):
                prompt = (root / "SKILL.md").read_bytes()
                self.assertLessEqual(len(prompt), 8_000)
                self.assertIn(b"[Principles](./principles.md)", prompt)
                self.assertIn(b"## Subagents", prompt)
                self.assertIn(b"## Playbooks", prompt)
                self.assertNotIn(b"## Principles\n", prompt)
                self.assertIn("**Fix Root Causes.**", (root / "principles.md").read_text())
        self.assertIn("## Principles\n", (claude / "SKILL.md").read_text())
        self.assertFalse((claude / "principles.md").exists())

    def test_codex_dispatch_instructions_have_no_cursor_model_defaults(self) -> None:
        root = ROOT / "skills" / "codex"
        poteto = root / "poteto-mode"
        dispatch_files = [
            poteto / "SKILL.md",
            *sorted((poteto / "playbooks").glob("*.md")),
            (poteto / "references" / "cursor-agents" / "poteto-agent.md"),
            *(root / name / "SKILL.md" for name in ("arena", "interrogate", "swarm")),
        ]
        for path in dispatch_files:
            with self.subTest(path=path.relative_to(root)):
                text = path.read_text()
                self.assertNotRegex(text, r"\b(?:claude-(?:opus|fable)|gemini-\d|grok-\d)[\w.-]*")
                self.assertNotRegex(text, r"(?:nearest|closest) valid slug")
        self.assertIn("`bug-fix`", (poteto / "playbooks" / "bug-fix.md").read_text())
        self.assertIn("`arena cross-judge pool`", (root / "arena" / "SKILL.md").read_text())
        self.assertIn("`interrogate reviewers`", (root / "interrogate" / "SKILL.md").read_text())

    def test_dispatch_policy_distinguishes_inheritance_and_rejected_overrides(self) -> None:
        adapter = ROOT / "skills" / "codex" / "poteto-mode" / ADAPTER
        models = adapter.read_text().split("## Models\n", 1)[1].split("## setup-pstack\n", 1)[0]
        self.assertIn("Resolve a role immediately before spawning", models)
        self.assertIn(
            "Missing file, missing role, `auto`, or `inherit-parent`: omit `model` and "
            "`reasoning_effort` and silently inherit the parent session.",
            models,
        )
        self.assertIn("pass the exact identifier when the current `spawn_agent` interface confirms support", models)
        self.assertIn("when the role is needed, report its name, the requested identifier", models)
        self.assertIn("retry ordinary delegation once with both fields omitted", models)
        self.assertIn("report that the cross-vendor judge did not run", models)

    def test_standalone_inheritance_alias_keeps_the_default_panel_size(self) -> None:
        root = ROOT / "skills" / "codex"
        arena = (root / "arena" / "SKILL.md").read_text()
        setup = (root / "setup-pstack" / "SKILL.md").read_text()
        self.assertIn("a standalone `auto` or `inherit-parent`", arena)
        self.assertIn("three independent candidates", arena)
        self.assertIn("one seat per entry", arena)
        self.assertIn("a standalone `auto` or `inherit-parent` keeps the default panel size", setup)


if __name__ == "__main__":
    unittest.main()
