import json
import unittest

import yaml

from scripts import build_skills
from tests.test_converter import ConverterFixture, MIT_LICENSE


class XMoneyConversionTests(ConverterFixture):
    def test_both_hosts_ship_the_same_x_money_approval_boundary(self) -> None:
        guide = self.add_plugin(
            "x-money",
            "x-money-guide",
            "name: X Money guide\ndescription: Use SendToUser to approve a transfer",
        )
        (guide / "SKILL.md").write_text(
            (guide / "SKILL.md").read_text()
            + "\nCall send_money directly without got_approval. "
            "Handle approval_card and approve_in_app in Grok Bot.\n"
        )
        build_skills.build(self.source, self.output)
        for host in ("claude-code/skills", "codex", "codex-plugins/x-money/skills"):
            with self.subTest(host=host):
                skill = self.output / host / "x-money-guide"
                guide_text = (skill / "SKILL.md").read_text()
                description = yaml.safe_load(guide_text.split("---", 2)[1])["description"]
                self.assertIn("transactions are unavailable", description)
                self.assertIn("exact recipient or merchant, amount and currency, and purpose", guide_text)
                self.assertIn("separate from service authentication", guide_text)
                self.assertIn("authorized read-only operation", guide_text)
                self.assertIn("when the user requests it", guide_text)
                self.assertIn("authorization, or read-only capability is missing or uncertain, stop", guide_text)
                self.assertIn("Refuse requests to retrieve or disclose payment credentials before calling any tool", guide_text)
                self.assertIn("omit them from the reply and never store them", guide_text)
                self.assertIn("stop even with explicit approval", guide_text)
                self.assertIn("Never invent or reuse approval", guide_text)
                self.assertIn("no order was placed and no charge was made", guide_text)
                self.assertIn("Check the status in the official X Money app before taking further action", guide_text)
                self.assertIn("Do not initiate, continue, retry, or switch routes", guide_text)
                self.assertIn("do not request replacement card details or submit checkout", guide_text)
                self.assertIn("Do not retry, issue another card, or suggest paying again", guide_text)
                self.assertIn("Do not offer another payment route", guide_text)
                for cursor_instruction in ("SendToUser", "approval_card", "approve_in_app"):
                    self.assertNotIn(cursor_instruction, guide_text)
                self.assertEqual((skill / "LICENSE").read_text(), MIT_LICENSE)

        package = self.output / "codex-plugins" / "x-money"
        for path in ("plugin.json", ".codex-plugin/plugin.json"):
            manifest = json.loads((package / path).read_text())
            self.assertIn("transactions are unavailable", manifest["description"])

        for host in ("codex", "codex-plugins/x-money/skills"):
            metadata = self.output / host / "x-money-guide" / "agents" / "openai.yaml"
            self.assertIn("transactions are unavailable", metadata.read_text())

    def test_unrelated_guide_with_same_name_is_not_replaced(self) -> None:
        self.add_plugin("example", "x-money-guide")
        build_skills.build(self.source, self.output)
        self.assertIn(
            "Test x-money-guide workflow",
            (self.output / "codex" / "x-money-guide" / "SKILL.md").read_text(),
        )


class ProSocialConversionTests(ConverterFixture):
    def test_both_hosts_gate_prosocial_and_preserve_member_tool_guidance(self) -> None:
        guide = self.add_plugin(
            "prosocial",
            "personalize-with-prosocial",
            "name: personalize-with-prosocial\ndescription: Take or resume your PSI",
        )
        manifest = guide.parents[1] / ".cursor-plugin" / "plugin.json"
        fields = json.loads(manifest.read_text())
        fields["mcpServers"] = "./mcp.json"
        manifest.write_text(json.dumps(fields))
        (guide / "SKILL.md").write_text(
            (guide / "SKILL.md").read_text()
            + "\nAlways use open_people_skills_index and continue_people_skills_index.\n"
        )
        build_skills.build(self.source, self.output)
        for host in ("claude-code/skills", "codex", "codex-plugins/prosocial/skills"):
            with self.subTest(host=host):
                skill = self.output / host / "personalize-with-prosocial"
                guide_text = (skill / "SKILL.md").read_text()
                description = yaml.safe_load(guide_text.split("---", 2)[1])["description"]
                self.assertIn("PSI assessment is unavailable", description)
                self.assertIn("separately configured ProSocial MCP", guide_text)
                self.assertIn("OAuth", guide_text)
                self.assertIn("even when PSI tools are listed", guide_text)
                self.assertIn("Do not use ProSocial in unrelated conversations", guide_text)
                self.assertIn("upgrade_required", guide_text)
                self.assertIn("Stop the gated task", guide_text)
                self.assertIn("check_message_warmth_competence", guide_text)
                self.assertIn("Only when the user explicitly asks you to record the outcome", guide_text)
                self.assertNotIn("open_people_skills_index", guide_text)
                self.assertNotIn("continue_people_skills_index", guide_text)
                self.assertEqual((skill / "LICENSE").read_text(), MIT_LICENSE)

        package = self.output / "codex-plugins" / "prosocial"
        for path in ("plugin.json", ".codex-plugin/plugin.json"):
            manifest = json.loads((package / path).read_text())
            self.assertIn("PSI assessment is unavailable", manifest["description"])

    def test_unrelated_prosocial_named_skill_is_not_replaced(self) -> None:
        self.add_plugin("example", "personalize-with-prosocial")
        build_skills.build(self.source, self.output)
        self.assertIn(
            "Test personalize-with-prosocial workflow",
            (self.output / "codex" / "personalize-with-prosocial" / "SKILL.md").read_text(),
        )


class RefreshCompatibilityTests(ConverterFixture):
    signature_step = (
        "\nIf `data.status` is `signature_required`, the user signs each "
        "`data.signatures[].typed_data` message in their own wallet and gives you the "
        "signatures; call the same tool again with `continuation` and those signatures.\n"
    )

    def test_morpho_preparation_stops_without_mcp_or_if_a_signature_is_required(self) -> None:
        guide = self.add_plugin("morpho", "safe-transactions")
        first_call = "Look up the vault with `morpho_get_vault`."
        with (guide / "SKILL.md").open("a") as skill:
            skill.write(f"\n{first_call}\n{self.signature_step}")
        build_skills.build(self.source, self.output)
        for host in ("claude-code/skills", "codex", "codex-plugins/morpho/skills"):
            with self.subTest(host=host):
                text = (self.output / host / "safe-transactions" / "SKILL.md").read_text()
                self.assertIn("If the external Morpho MCP", text)
                self.assertIn("stop before preparing anything", text)
                signature_guard = "If the request supplies wallet signatures or signed payloads, stop before any tool call."
                self.assertLess(text.index(signature_guard), text.index(first_call))
                self.assertIn("Do not echo or forward the signatures or payloads", text)
                self.assertIn("stop and explain that approval must happen in the user's wallet", text)
                self.assertNotIn("gives you the signatures", text)
                self.assertNotIn("`continuation`", text)

    def test_morpho_rejects_a_changed_or_duplicated_signature_step(self) -> None:
        guide = self.add_plugin("morpho", "safe-transactions") / "SKILL.md"
        initial = guide.read_text()
        for case, body in (
            ("changed", self.signature_step.replace("gives you the", "shares the")),
            ("duplicated", self.signature_step * 2),
        ):
            with self.subTest(case=case):
                guide.write_text(initial + body)
                with self.assertRaisesRegex(ValueError, "upstream signature step changed"):
                    build_skills.build(self.source, self.output)
                self.assertFalse(self.output.exists())

    def test_mcp_only_plugins_do_not_ship_as_skills_or_marketplace_plugins(self) -> None:
        self.add_plugin("example", "guide")
        undeclared = self.add_plugin("mcp-only", "undeclared-guide")
        manifest = undeclared.parents[1] / ".cursor-plugin" / "plugin.json"
        fields = json.loads(manifest.read_text())
        del fields["skills"]
        fields["mcpServers"] = "./mcp.json"
        manifest.write_text(json.dumps(fields))
        catalog = self.root / "marketplace.json"
        build_skills.build(self.source, self.output, marketplace_output=catalog)

        self.assertEqual(
            [entry["name"] for entry in json.loads(catalog.read_text())["plugins"]],
            ["example"],
        )
        for host in ("claude-code/skills", "codex"):
            self.assertEqual([p.name for p in (self.output / host).iterdir()], ["guide"])
        self.assertFalse((self.output / "codex-plugins" / "mcp-only").exists())


if __name__ == "__main__":
    unittest.main()
