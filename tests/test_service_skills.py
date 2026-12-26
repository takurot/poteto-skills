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


if __name__ == "__main__":
    unittest.main()
