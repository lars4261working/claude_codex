"""skills 列舉測試：用暫存 SKILL.md，不依賴使用者實際環境。"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.chat.skills as skills_mod


def write_skill(base: Path, name: str, desc: str):
    d = base / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f'---\nname: "{name}"\ndescription: "{desc}"\n---\n# {name}\n',
        encoding="utf-8")


class SkillsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-skills-"))
        self._orig = (skills_mod.CODEX_HOME, skills_mod.HOME)
        skills_mod.CODEX_HOME = self.tmp / "codex"
        skills_mod.HOME = self.tmp / "home"

    def tearDown(self):
        skills_mod.CODEX_HOME, skills_mod.HOME = self._orig

    def test_codex_enumeration(self):
        write_skill(skills_mod.CODEX_HOME / "skills" / ".system", "imagegen",
                    "generate images")
        write_skill(skills_mod.CODEX_HOME / "skills", "myskill", "my custom")
        got = {s["name"]: s["description"] for s in skills_mod.list_skills("codex")}
        self.assertEqual(got["imagegen"], "generate images")
        self.assertIn("myskill", got)

    def test_claude_enumeration_incl_marketplace(self):
        write_skill(skills_mod.HOME / ".claude" / "skills", "user-skill", "u")
        write_skill(
            skills_mod.HOME / ".claude" / "plugins" / "marketplaces" / "mk"
            / "plugins" / "p" / "skills", "mp-skill", "m")
        names = {s["name"] for s in skills_mod.list_skills("claude")}
        self.assertIn("user-skill", names)
        self.assertIn("mp-skill", names)

    def test_unknown_backend_empty(self):
        self.assertEqual(skills_mod.list_skills("auto"), [])

    def test_prefix_mentions_skill(self):
        self.assertIn("imagegen", skills_mod.skill_prefix("imagegen"))

    def test_frontmatter_single_quotes_and_block_scalar(self):
        base = skills_mod.CODEX_HOME / "skills"
        d = base / "sq"
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(
            "---\nname: 'imagegen'\ndescription: >\n---\n", encoding="utf-8")
        got = {s["name"]: s["description"] for s in skills_mod.list_skills("codex")}
        self.assertIn("imagegen", got)          # 單引號被剝除
        self.assertNotIn("'imagegen'", got)
        self.assertEqual(got["imagegen"], "")   # 區塊標記 > 視為無內文


if __name__ == "__main__":
    unittest.main()
