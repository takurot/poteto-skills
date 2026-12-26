import json
import re
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from scripts import build_skills
from tests.test_converter import ConverterFixture

ROOT = Path(__file__).resolve().parents[1]
RELATIVE_LINK = re.compile(r"]\((\.{1,2}/[^)\s]+)")
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.DOTALL)
FENCE = re.compile(r"(?m)^ {0,3}(?:(`{3,})[^`\n]*|(~{3,})[^\n]*)$")
FAKE_REVISION = "0123456789abcdef0123456789abcdef01234567"


def skill_roots() -> list[tuple[str, Path]]:
    return [
        ("claude-code", ROOT / "skills" / "claude-code" / "skills"),
        ("codex", ROOT / "skills" / "codex"),
    ]


def relative_links(text: str) -> Iterator[str]:
    # Remove fenced code before matching spans, so an unmatched delimiter in an
    # example cannot pair with one in the surrounding prose.
    prose = []
    cursor = 0
    while opening := FENCE.search(text, cursor):
        prose.append(text[cursor:opening.start()])
        fence = opening[1] or opening[2]
        closing = re.compile(rf"(?m)^ {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*$")
        end = closing.search(text, opening.end())
        cursor = end.end() if end else len(text)
    prose.append(text[cursor:])
    for paragraph in re.split(r"\n[ \t]*\n", "\n\n".join(prose)):
        rendered = CODE_SPAN.sub(" ", paragraph)
        for destination in RELATIVE_LINK.findall(rendered):
            yield unquote(urlsplit(destination).path)


def broken_relative_links(root: Path, names: set[str]) -> list[str]:
    root = root.resolve()
    skill_dirs = {p for p in root.iterdir() if p.name in names and p.is_dir() and not p.is_symlink()}
    broken: list[str] = []
    for skill_dir in sorted(skill_dirs):
        for file in sorted(skill_dir.rglob("*.md")):
            text = file.read_text(encoding="utf-8")
            if file == skill_dir / "SKILL.md":
                _, text = build_skills.split_frontmatter(text, file)
            for link in relative_links(text):
                target = (file.parent / link).resolve()
                if not target.exists() or not any(target.is_relative_to(p) for p in skill_dirs):
                    broken.append(f"{file.relative_to(root)} -> {link}")
    return broken


class GeneratedLinkTests(unittest.TestCase):
    def test_relative_links_stay_inside_the_skill_or_reach_a_sibling_skill(self) -> None:
        names = {s["name"] for s in json.loads((ROOT / "skills" / "manifest.json").read_text())["skills"]}
        for host, root in skill_roots():
            with self.subTest(host=host):
                self.assertEqual({p.name for p in root.iterdir() if p.is_dir()}, names)
                self.assertEqual(broken_relative_links(root, names), [])

    def test_checks_rendered_links_and_images_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "guide"
            skill.mkdir()
            sibling = root / "sibling"
            sibling.mkdir()
            (sibling / "present file.md").touch()
            (root / "outside.png").touch()
            (skill / "symlink.png").symlink_to(root / "outside.png")
            document = skill / "SKILL.md"
            document.write_text(
                '---\nname: guide\ndescription: "[example](./metadata.md)"\n---\n\n'
                '`[guide](./missing.md)` and ``![placeholder](../outside.png)``\n\n'
                '```md\n[example](./fenced.md)\n```\n\n'
                '[actual guide](./missing.md#section) and ![image](../outside.png)\n\n'
                '[sibling](../sibling/present%20file.md?mode=full#intro)\n\n'
                '![escape](./%2e%2e/outside.png) and ![symlink](./symlink.png)\n\n'
                '[unused]: ./unused.md\n',
                encoding="utf-8",
            )
            self.assertEqual(
                broken_relative_links(root, {"guide", "sibling"}),
                [
                    "guide/SKILL.md -> ./missing.md",
                    "guide/SKILL.md -> ../outside.png",
                    "guide/SKILL.md -> ./../outside.png",
                    "guide/SKILL.md -> ./symlink.png",
                ],
            )


class ExternalLinkConversionTests(ConverterFixture):
    def build_with_link(self, link: str, *, revision: str | None = FAKE_REVISION) -> str:
        skill_directory = self.add_plugin("alpha", "guide")
        (skill_directory / "SKILL.md").write_text(
            f"---\nname: guide\ndescription: Test guide workflow\n---\n\nSee [docs]({link}).\n",
            encoding="utf-8",
        )
        (self.source / "alpha" / "docs").mkdir()
        (self.source / "alpha" / "docs" / "page.md").write_text("# Page\n", encoding="utf-8")
        with mock.patch.object(build_skills, "source_revision", return_value=revision):
            build_skills.build(self.source, self.output)
        return (self.output / "codex" / "guide" / "SKILL.md").read_text(encoding="utf-8")

    def test_link_to_an_unbundled_upstream_file_becomes_a_pinned_permalink(self) -> None:
        text = self.build_with_link("../../docs/page.md#intro")
        self.assertIn(
            f"(https://github.com/cursor/plugins/blob/{FAKE_REVISION}/alpha/docs/page.md#intro)",
            text,
        )
        self.assertNotIn("../../docs", text)

    def test_link_to_a_missing_upstream_file_fails_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "missing.md"):
            self.build_with_link("../../docs/missing.md")

    def test_external_link_without_a_source_revision_fails_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "revision"):
            self.build_with_link("../../docs/page.md", revision=None)

    def test_links_inside_the_skill_and_to_sibling_skills_are_kept(self) -> None:
        skill_directory = self.add_plugin("alpha", "guide")
        sibling = self.source / "alpha" / "skills" / "other"
        sibling.mkdir()
        (sibling / "SKILL.md").write_text(
            "---\nname: other\ndescription: Test other workflow\n---\n\n# Other\n",
            encoding="utf-8",
        )
        (skill_directory / "references").mkdir()
        (skill_directory / "references" / "note.md").write_text("# Note\n", encoding="utf-8")
        (skill_directory / "SKILL.md").write_text(
            "---\nname: guide\ndescription: Test guide workflow\n---\n\n"
            "[note](references/note.md) and [other](../other/SKILL.md)\n",
            encoding="utf-8",
        )
        with mock.patch.object(build_skills, "source_revision", return_value=None):
            build_skills.build(self.source, self.output)
        text = (self.output / "codex" / "guide" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("(references/note.md)", text)
        self.assertIn("(../other/SKILL.md)", text)


if __name__ == "__main__":
    unittest.main()
