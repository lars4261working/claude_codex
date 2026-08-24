"""自動路由 + 生圖顯示測試。路由分類 monkeypatch 掉，不呼叫真實模型。"""

import json
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.chat.server as server_mod
from ccb.chat.router import classify_by_keyword
from ccb.config import DEFAULTS

# 關鍵字表現在來自設定（routes[*].keywords），測的是預設那一份
DEFAULT_ROUTES = DEFAULTS["routes"]
from tests.fake_backend import make_fake
from tests.test_server import api, free_port, start_server, wait_idle


class KeywordRouterTest(unittest.TestCase):
    def test_keyword_categories(self):
        cases = {
            "幫我找一下 config 檔在哪": "find_files",
            "列出所有測試檔": "find_files",
            "畫一張貓咪海報": "image",
            "生成一張 logo 圖片": "image",
            "幫我重構這個函式並加測試": "code",
            "今天禮拜幾": "general",
        }
        for msg, exp in cases.items():
            self.assertEqual(classify_by_keyword(DEFAULT_ROUTES, msg), exp, msg)


class AutoRouteServerTest(unittest.TestCase):
    def _patch_classify(self, backend, model, category="test"):
        import ccb.chat.engine as engine_mod
        engine_mod.classify = lambda project, text: {
            "backend": backend, "model": model, "category": category,
            "reason": f"測試 → {category}",
        }

    def test_auto_routes_to_chosen_backend(self):
        self._patch_classify("codex", "")
        base, _ = start_server({
            "claude": make_fake(reply="不該被呼叫"),
            "codex": make_fake(reply="codex 回覆", session_id="tid"),
        })
        cid = api(base, "/api/new", {})["current"]["id"]
        api(base, "/api/send", {"text": "畫張圖", "backend": "auto", "conv_id": cid})
        st = wait_idle(base)
        last = st["current"]["messages"][-1]
        self.assertEqual(last["backend"], "codex")
        self.assertEqual(last["text"], "codex 回覆")

    def test_auto_route_broadcasts_route_event(self):
        self._patch_classify("claude", "sonnet", "find_files")
        base, hub = start_server({"claude": make_fake(), "codex": make_fake()})
        cid = api(base, "/api/new", {})["current"]["id"]
        q = hub.subscribe()
        api(base, "/api/send", {"text": "找檔案", "backend": "auto", "conv_id": cid})
        wait_idle(base)
        time.sleep(0.3)
        types = []
        while not q.empty():
            types.append(json.loads(q.get()))
        route = [e for e in types if e["type"] == "route"]
        self.assertTrue(route)
        self.assertEqual(route[0]["backend"], "claude")
        self.assertEqual(route[0]["model"], "sonnet")


class ImageServingTest(unittest.TestCase):
    def _make_png(self) -> str:
        # 最小合法 PNG（1x1）
        png = bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
            "890000000d49444154789c6360000002000154a24f5f0000000049454e44ae426082")
        d = Path(tempfile.mkdtemp())
        p = d / "exec-abc123.png"
        p.write_bytes(png)
        return str(p)

    def test_generated_image_stored_and_served(self):
        img = self._make_png()
        base, hub = start_server({
            "claude": make_fake(),
            "codex": make_fake(reply="圖來了", images=[img]),
        })
        cid = api(base, "/api/new", {})["current"]["id"]
        api(base, "/api/send", {"text": "畫圖", "backend": "codex", "conv_id": cid})
        st = wait_idle(base)
        msg = st["current"]["messages"][-1]
        self.assertTrue(msg.get("images"), "訊息應帶 images")
        rel = msg["images"][0]
        self.assertTrue(rel.endswith("exec-abc123.png"))
        # 透過 /api/image 取得，且 bytes 相符
        req = urllib.request.Request(
            base + "/api/image?p=" + urllib.parse.quote(rel))
        with urllib.request.urlopen(req, timeout=5) as res:
            self.assertEqual(res.headers.get("Content-Type"), "image/png")
            served = res.read()
        self.assertEqual(served, Path(img).read_bytes())

    def test_path_traversal_blocked(self):
        base, _ = start_server({"claude": make_fake(), "codex": make_fake()})
        for bad in ("../../etc/passwd", "..%2f..%2fsecret", "/etc/passwd"):
            req = urllib.request.Request(
                base + "/api/image?p=" + urllib.parse.quote(bad))
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 404, bad)
            ctx.exception.close()

    def test_image_delivery_failure_cannot_be_reported_as_success(self):
        img = self._make_png()
        base, _ = start_server({
            "claude": make_fake(),
            "codex": make_fake(
                reply="圖已生成並顯示給你。",
                images=[img],
                completion={"task_completed": True,
                            "required_effects": ["image"],
                            "missing_effects": []},
            ),
        })
        cid = api(base, "/api/new", {})["current"]["id"]
        with mock.patch("ccb.chat.engine.store_image", return_value=None):
            api(base, "/api/send",
                {"text": "畫圖", "backend": "codex", "conv_id": cid})
            st = wait_idle(base)

        msg = st["current"]["messages"][-1]
        self.assertFalse(msg["ok"])
        self.assertFalse(msg.get("images"))
        self.assertIn("無法複製", msg["error"])
        self.assertNotIn("圖已生成並顯示", msg["text"])
        rendered_text = "".join(
            part.get("v", "") for part in msg.get("parts", [])
            if part.get("t") == "text")
        self.assertEqual(rendered_text, msg["text"])
        self.assertNotIn("圖已生成並顯示", rendered_text)
        self.assertFalse(msg["completion"]["task_completed"])
        self.assertIn("image_delivery", msg["completion"]["missing_effects"])


if __name__ == "__main__":
    import urllib.parse  # noqa: F401  （供 quote 使用）
    unittest.main()
