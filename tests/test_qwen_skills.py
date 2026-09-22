"""本機 Qwen 的 Skill 發現與載入（qwen-skills）。

這裡測的重點不是「找不找得到」，而是**找不到的時候有沒有說為什麼**，以及那些
驗證有沒有真的擋住東西。Skill 來自檔案系統，可能是使用者從別處抄來的——
半載入一份指令比完全沒有更糟。

零模型、零網路，全部在 tempfile 裡。
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent import skills


def write_skill(root: Path, name: str, *, front=True, description="做某件事",
                body="照著做就對了", skill_name=None) -> Path:
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "SKILL.md"
    header = ""
    if front:
        header = ("---\n"
                  f"name: {skill_name if skill_name is not None else name}\n"
                  + (f"description: {description}\n" if description else "")
                  + "---\n")
    path.write_text(header + body, encoding="utf-8")
    return path


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ccb-skills-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "skills"
        self.root.mkdir()


# ================================================== 1. 發現

class DiscoveryTest(_Tmp):
    def test_valid_skill_is_found_with_its_source_root(self):
        write_skill(self.root, "tidy-imports", description="整理 import")
        found = skills.discover([self.root])

        self.assertEqual(len(found.skills), 1)
        skill = found.skills[0]
        self.assertEqual(skill.name, "tidy-imports")
        self.assertEqual(skill.description, "整理 import")
        self.assertEqual(skill.root, self.root)
        self.assertEqual(found.rejected, ())

    def test_nested_skills_are_found_within_the_depth_bound(self):
        write_skill(self.root / "group", "inner", description="巢狀的")
        self.assertEqual(len(skills.discover([self.root]).skills), 1)

    def test_too_deep_is_not_reached(self):
        deep = self.root / "a" / "b" / "c" / "d"
        write_skill(deep, "buried", description="太深了")
        self.assertEqual(skills.discover([self.root]).skills, ())

    def test_missing_root_is_not_an_error(self):
        """任何一個 root 讀不到都不可以讓回合失敗。"""
        found = skills.discover([self.base / "nope", self.root])
        self.assertEqual(found.skills, ())
        self.assertEqual(found.rejected, ())

    def test_no_roots_at_all(self):
        for roots in (None, [], ()):
            with self.subTest(roots=roots):
                self.assertEqual(skills.discover(roots).skills, ())

    def test_count_is_bounded(self):
        for index in range(skills.MAX_SKILLS_PER_ROOT + 10):
            write_skill(self.root, f"s{index:03d}", description="x")
        found = skills.discover([self.root])
        self.assertLessEqual(len(found.skills), skills.MAX_SKILLS_PER_ROOT)


# ================================================== 2. 驗證擋得住東西

class ValidationTest(_Tmp):
    def _reason(self, found) -> str:
        self.assertEqual(found.skills, (), "這個候選不該通過")
        self.assertEqual(len(found.rejected), 1)
        return found.rejected[0].reason

    def test_missing_name_is_skipped_with_a_reason(self):
        write_skill(self.root, "anon", skill_name="")
        self.assertIn("name", self._reason(skills.discover([self.root])))

    def test_missing_description_is_skipped(self):
        """description 是模型判斷要不要用它的唯一依據。"""
        write_skill(self.root, "bare", description="")
        self.assertIn("description", self._reason(skills.discover([self.root])))

    def test_no_frontmatter_at_all_is_skipped(self):
        write_skill(self.root, "plain", front=False)
        self.assertIn("name", self._reason(skills.discover([self.root])))

    def test_unsafe_name_is_skipped(self):
        # frontmatter 是行導向的，換行不可能進到 scalar；這裡只測真的會出現的。
        for bad in ("../escape", "a/b", ".hidden", "x" * 200):
            with self.subTest(bad=bad):
                root = self.base / f"r{abs(hash(bad))}"
                root.mkdir()
                write_skill(root, "entry", skill_name=bad)
                self.assertIn("name", self._reason(skills.discover([root])))

    def test_oversized_skill_is_skipped(self):
        write_skill(self.root, "huge", body="x" * (skills.MAX_SKILL_BYTES + 100))
        self.assertIn("超過上限", self._reason(skills.discover([self.root])))

    def test_symlink_escaping_the_root_is_skipped(self):
        outside = self.base / "outside"
        outside.mkdir()
        real = write_skill(outside, "sneaky", description="在外面")

        directory = self.root / "link"
        directory.mkdir()
        try:
            (directory / "SKILL.md").symlink_to(real)
        except (OSError, NotImplementedError):
            self.skipTest("這個平台建不了 symlink")

        self.assertIn("逃逸", self._reason(skills.discover([self.root])))

    def test_one_bad_entry_does_not_stop_the_others(self):
        write_skill(self.root, "good", description="沒問題")
        write_skill(self.root, "bad", skill_name="")

        found = skills.discover([self.root])
        self.assertEqual([s.name for s in found.skills], ["good"])
        self.assertEqual(len(found.rejected), 1)


# ================================================== 3. 同名不靜默覆蓋

class CollisionTest(_Tmp):
    def test_first_root_wins_and_the_loser_is_recorded(self):
        second = self.base / "second"
        second.mkdir()
        write_skill(self.root, "shared", description="先掃到的")
        write_skill(second, "shared", description="後掃到的")

        found = skills.discover([self.root, second])
        self.assertEqual(len(found.skills), 1)
        self.assertEqual(found.skills[0].description, "先掃到的")
        self.assertEqual(len(found.rejected), 1)
        self.assertIn("同名", found.rejected[0].reason)

    def test_root_order_decides_not_the_filesystem(self):
        second = self.base / "second"
        second.mkdir()
        write_skill(self.root, "shared", description="A")
        write_skill(second, "shared", description="B")

        self.assertEqual(
            skills.discover([second, self.root]).skills[0].description, "B")


# ================================================== 4. 載入：顯式引用才讀

class LoadTest(_Tmp):
    def _skill(self, body) -> skills.Skill:
        write_skill(self.root, "worker", description="做事", body=body)
        found = skills.discover([self.root])
        self.assertEqual(len(found.skills), 1)
        return found.skills[0]

    def test_instructions_load_in_full(self):
        skill = self._skill("第一步\n第二步\n第三步")
        instructions, refs, missing = skills.load(skill)

        self.assertIn("第三步", instructions)
        self.assertEqual(refs, [])
        self.assertEqual(missing, [])

    def test_only_explicitly_referenced_files_are_read(self):
        skill = self._skill("詳見 [說明](used.md)")
        (self.root / "worker" / "used.md").write_text("有被提到", encoding="utf-8")
        (self.root / "worker" / "unused.md").write_text("沒被提到", encoding="utf-8")

        _, refs, missing = skills.load(skill)
        self.assertEqual(len(refs), 1)
        self.assertIn("有被提到", refs[0])
        self.assertNotIn("沒被提到", "".join(refs))
        self.assertEqual(missing, [])

    def test_backtick_reference_is_recognised(self):
        skill = self._skill("參考 `notes.md` 裡的說明")
        (self.root / "worker" / "notes.md").write_text("反引號", encoding="utf-8")

        _, refs, _ = skills.load(skill)
        self.assertIn("反引號", "".join(refs))

    def test_missing_reference_is_reported_but_skill_still_applies(self):
        skill = self._skill("詳見 [說明](gone.md)")
        instructions, refs, missing = skills.load(skill)

        self.assertIn("詳見", instructions, "指令本身仍然要生效")
        self.assertEqual(refs, [])
        self.assertTrue(any("gone.md" in item for item in missing))

    def test_reference_outside_the_root_is_refused(self):
        outside = self.base / "secret.md"
        outside.write_text("不該被讀到", encoding="utf-8")
        skill = self._skill("詳見 [x](../../secret.md)")

        _, refs, missing = skills.load(skill)
        self.assertEqual(refs, [])
        self.assertTrue(any("外面" in item for item in missing))

    def test_oversized_reference_is_refused(self):
        skill = self._skill("詳見 [big](big.md)")
        (self.root / "worker" / "big.md").write_text(
            "y" * (skills.MAX_REFERENCE_BYTES + 100), encoding="utf-8")

        _, refs, missing = skills.load(skill)
        self.assertEqual(refs, [])
        self.assertTrue(any("超過上限" in item for item in missing))

    def test_urls_and_anchors_are_not_treated_as_files(self):
        skill = self._skill("見 [網頁](https://example.com) 與 [章節](#part)")
        _, refs, missing = skills.load(skill)
        self.assertEqual((refs, missing), ([], []))


# ================================================== 5. 預設 root

class DefaultRootsTest(_Tmp):
    def test_project_root_takes_priority_over_the_user_one(self):
        roots = skills.default_roots(self.base / "proj", home=self.base / "home")
        self.assertEqual(roots[0], self.base / "proj" / ".qwen" / "skills")
        self.assertEqual(roots[1], self.base / "home" / ".qwen" / "skills")

    def test_without_a_project_only_the_user_root(self):
        roots = skills.default_roots(None, home=self.base / "home")
        self.assertEqual(roots, [self.base / "home" / ".qwen" / "skills"])


if __name__ == "__main__":
    unittest.main()
