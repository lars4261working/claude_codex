"""自動初始化：使用指令在未 init 的資料夾應自動建立 .ai-shared/（僅儲存）。"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.config import Project
from ccb.initproj import ensure_shared, init_project


class EnsureSharedTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ccb-autoinit-"))

    def test_creates_storage_only(self):
        project = Project(self.dir)
        self.assertFalse(project.is_initialized())
        created = ensure_shared(project)
        self.assertTrue(created)
        self.assertTrue(project.shared_dir.is_dir())
        self.assertTrue(project.config_file.is_file())
        self.assertTrue((project.shared_dir / ".gitignore").is_file())
        # 關鍵：不得碰使用者的 CLAUDE.md / AGENTS.md
        self.assertFalse((self.dir / "CLAUDE.md").exists())
        self.assertFalse((self.dir / "AGENTS.md").exists())

    def test_idempotent(self):
        project = Project(self.dir)
        self.assertTrue(ensure_shared(project))
        self.assertFalse(ensure_shared(project))   # 第二次不再建立

    def test_uses_parent_project_when_nested(self):
        project = Project(self.dir)
        ensure_shared(project)
        sub = self.dir / "a" / "b"
        sub.mkdir(parents=True)
        # 子資料夾應解析到父層專案根，不另建 .ai-shared
        nested = Project(sub)
        # macOS 的 tempfile 可回 /var，Path.resolve() 會成 /private/var；
        # 比較正規路徑才是同一個專案。
        self.assertEqual(nested.root.resolve(), self.dir.resolve())
        self.assertFalse(ensure_shared(nested))
        self.assertFalse((sub / ".ai-shared").exists())

    def test_full_init_injects_memory_files(self):
        project = Project(self.dir)
        init_project(project)
        self.assertTrue((self.dir / "CLAUDE.md").is_file())
        self.assertTrue((self.dir / "AGENTS.md").is_file())
        self.assertIn("HANDOFF", (self.dir / "CLAUDE.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
