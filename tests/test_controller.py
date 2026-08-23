"""TuiController 狀態機測試（不含 curses，用假後端，不呼叫真實模型）。"""

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.chat.engine as engine_mod
from ccb.chat.controller import TuiController
from ccb.config import Project
from tests.fake_backend import make_fake


def make_controller(backends, classify_result=None):
    tmp = Path(tempfile.mkdtemp(prefix="ccb-ctl-"))
    (tmp / ".ai-shared").mkdir()
    engine_mod.BACKEND_CLASSES = backends
    if classify_result is not None:
        engine_mod.classify = lambda project, text: classify_result
    return TuiController(Project(tmp))


def wait_idle(ctl, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not ctl.busy:
            return
        time.sleep(0.02)
    raise TimeoutError


class ControllerTest(unittest.TestCase):
    def test_send_and_stream(self):
        ctl = make_controller({"claude": make_fake(reply="哈囉"),
                               "codex": make_fake()})
        ctl.mode = "claude"
        ctl.submit("你好")
        wait_idle(ctl)
        msgs = ctl.conv.messages
        self.assertEqual(msgs[0]["text"], "你好")
        self.assertEqual(msgs[1]["text"], "哈囉")
        self.assertEqual(msgs[1]["backend"], "claude")
        self.assertIsNone(ctl.pending)          # 串流結束後緩衝清空
        self.assertFalse(ctl.busy)

    def test_commands_switch_mode_and_model(self):
        ctl = make_controller({"claude": make_fake(), "codex": make_fake()})
        ctl.handle_input("/codex")
        self.assertEqual(ctl.mode, "codex")
        ctl.handle_input("/model gpt-5")
        self.assertEqual(ctl.model, "gpt-5")
        ctl.handle_input("/auto")
        self.assertEqual(ctl.mode, "auto")

    def test_qwen_command_and_full_history_options(self):
        qwen = make_fake(reply="本機回覆", session_id=None)
        ctl = make_controller({"claude": make_fake(), "codex": make_fake(),
                               "qwen": qwen})
        ctl.conv.add_user("之前貼的文件")
        ctl.conv.add_assistant("claude", None, "收到", True)
        ctl.conv.mark_seen("qwen")  # 即使水位線在最後，Qwen 仍要重帶全文

        ctl.handle_input("/qwen")
        self.assertEqual(ctl.mode, "qwen")
        ctl.submit("請繼續")
        wait_idle(ctl)

        call = qwen.last_call
        self.assertEqual(call["model"], "Qwen3.8-27B")
        # 新訊息原樣送出；歷史改以 role 訊息放在 options（工具迴圈需要真 role 結構）
        self.assertEqual(call["prompt"], "請繼續")
        history = call["options"]["qwen"]["history"]
        self.assertIn("之前貼的文件", "".join(m["content"] for m in history))
        self.assertTrue(call["options"]["qwen"]["history_has_other_ai"])
        self.assertIn("qwen_model_path", call["options"]["qwen"])
        self.assertFalse(call["options"]["qwen"]["qwen_enable_thinking"])
        self.assertEqual(ctl.conv.messages[-1]["backend"], "qwen")

    def test_auto_routes_via_engine(self):
        ctl = make_controller(
            {"claude": make_fake(reply="C"), "codex": make_fake(reply="X")},
            classify_result={"backend": "codex", "model": "", "category": "image",
                             "reason": "測試 → image"})
        ctl.mode = "auto"
        ctl.submit("畫張圖")
        wait_idle(ctl)
        self.assertEqual(ctl.conv.messages[-1]["backend"], "codex")

    def test_busy_rejects_second_send(self):
        ctl = make_controller({"claude": make_fake(reply="慢", delay=0.5),
                               "codex": make_fake()})
        ctl.mode = "claude"
        self.assertTrue(ctl.submit("第一"))
        self.assertFalse(ctl.submit("第二"))   # 忙碌中應拒絕
        wait_idle(ctl)

    def test_new_conversation_blocked_while_busy(self):
        ctl = make_controller({"claude": make_fake(reply="慢", delay=0.5),
                               "codex": make_fake()})
        ctl.mode = "claude"
        ctl.submit("問")
        old_id = ctl.conv.id
        ctl.handle_input("/new")               # 忙碌中不可換對話
        self.assertEqual(ctl.conv.id, old_id)
        wait_idle(ctl)

    def test_images_surface_in_message(self):
        d = Path(tempfile.mkdtemp())
        png = d / "exec-xyz.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
        ctl = make_controller({"claude": make_fake(),
                               "codex": make_fake(reply="圖", images=[str(png)])})
        ctl.mode = "codex"
        ctl.submit("生圖")
        wait_idle(ctl)
        last = ctl.conv.messages[-1]
        self.assertTrue(last.get("images"))
        self.assertTrue(last["images"][0].endswith("exec-xyz.png"))

    def test_snapshot_shape(self):
        ctl = make_controller({"claude": make_fake(), "codex": make_fake()})
        snap = ctl.snapshot()
        for key in ("mode", "model", "busy", "status", "title",
                    "messages", "pending", "pending_user", "notices"):
            self.assertIn(key, snap)

    def test_quit_command(self):
        ctl = make_controller({"claude": make_fake(), "codex": make_fake()})
        ctl.handle_input("/quit")
        self.assertTrue(ctl.should_quit)

    def test_permission_sandbox_cycle_and_passthrough(self):
        captured = {}

        class Spy:
            def __init__(self): pass
            def stop(self): pass
            def run(self, prompt, model, sid, cwd, options, on_event):
                captured.update(options)
                return {"text": "ok", "session_id": "s", "ok": True, "error": None,
                        "activities": [], "resume_failed": False, "images": []}
        ctl = make_controller({"claude": Spy, "codex": Spy})
        ctl.mode = "claude"
        ctl.permission = "default"; ctl.sandbox = "read-only"   # 固定起點
        ctl.cycle_permission()          # default → acceptEdits
        self.assertEqual(ctl.permission, "acceptEdits")
        ctl.cycle_sandbox()             # read-only → workspace-write
        self.assertEqual(ctl.sandbox, "workspace-write")
        ctl.submit("x"); wait_idle(ctl)
        self.assertEqual(captured["permission"], "acceptEdits")
        self.assertEqual(captured["sandbox"], "workspace-write")

    def test_defaults_come_from_config(self):
        ctl = make_controller({"claude": make_fake(), "codex": make_fake()})
        # config 預設：貼近原生「能在資料夾內做事」
        self.assertEqual(ctl.permission, "acceptEdits")
        self.assertEqual(ctl.sandbox, "workspace-write")

    def test_model_choices_and_apply(self):
        ctl = make_controller({"claude": make_fake(), "codex": make_fake()})
        choices = ctl.model_choices()
        labels = [c["label"] for c in choices]
        self.assertEqual(choices[0]["mode"], "auto")
        self.assertTrue(any("Claude · opus" == l for l in labels))
        self.assertTrue(any("Codex · 預設" == l for l in labels))
        self.assertTrue(any("Qwen · Qwen3.8-27B" == l for l in labels))
        ctl.apply_choice("codex", "gpt-5")
        self.assertEqual((ctl.mode, ctl.model), ("codex", "gpt-5"))

    def test_skill_choices_empty_in_auto(self):
        ctl = make_controller({"claude": make_fake(), "codex": make_fake()})
        ctl.mode = "auto"
        self.assertEqual(ctl.skill_choices(), [])

    def test_conversation_select_and_delete(self):
        ctl = make_controller({"claude": make_fake(reply="hi"), "codex": make_fake()})
        ctl.mode = "claude"
        ctl.submit("第一則"); wait_idle(ctl)
        first_id = ctl.conv.id
        ctl.new_conversation()
        second_id = ctl.conv.id
        self.assertNotEqual(first_id, second_id)
        # 切回第一個對話
        self.assertTrue(ctl.select_conversation(first_id))
        self.assertEqual(ctl.conv.id, first_id)
        # 刪掉第二個
        ctl.delete_conversation(second_id)
        ids = {c["id"] for c in ctl.list_conversations()}
        self.assertNotIn(second_id, ids)

    def test_session_usage_accumulates(self):
        ctl = make_controller({
            "claude": make_fake(reply="a", usage={"input": 1000, "output": 50,
                                                  "cost": 0.01}),
            "codex": make_fake()})
        ctl.mode = "claude"
        ctl.submit("一"); wait_idle(ctl)
        ctl.submit("二"); wait_idle(ctl)
        s = ctl.snapshot()["session"]
        self.assertEqual(s["turns"], 2)
        self.assertEqual(s["input"], 2000)
        self.assertEqual(s["output"], 100)
        self.assertAlmostEqual(s["cost"], 0.02, places=4)
        self.assertEqual(s["last_input"], 1000)

    def test_rate_limit_captured(self):
        rl = {"rateLimitType": "five_hour", "status": "allowed",
              "resetsAt": 9999999999}
        ctl = make_controller({"claude": make_fake(reply="a", rate_limit=rl),
                               "codex": make_fake()})
        ctl.mode = "claude"
        ctl.submit("問"); wait_idle(ctl)
        self.assertEqual(ctl.snapshot()["rate_limit"]["rateLimitType"], "five_hour")
        self.assertEqual(ctl.snapshot()["rate_limit"]["resetsAt"], 9999999999)

    def test_select_blocked_while_busy(self):
        ctl = make_controller({"claude": make_fake(reply="慢", delay=0.5),
                               "codex": make_fake()})
        ctl.mode = "claude"
        ctl.submit("問")
        self.assertFalse(ctl.select_conversation("whatever"))
        wait_idle(ctl)


class ThinkingBlockTest(unittest.TestCase):
    """點開的是「這一段思考」，不是整場對話的思考（那是 /think）。"""

    def setUp(self):
        self.ctl = make_controller({})

    def test_toggle_is_per_block(self):
        self.ctl.toggle_thinking_block("1.000000#0")
        self.ctl.toggle_thinking_block("2.000000#1")
        self.assertEqual(self.ctl.expanded_thinking, {"1.000000#0", "2.000000#1"})
        self.ctl.toggle_thinking_block("1.000000#0")
        self.assertEqual(self.ctl.expanded_thinking, {"2.000000#1"})

    def test_block_toggle_does_not_touch_the_global_switch(self):
        self.ctl.toggle_thinking_block("1.000000#0")
        self.assertFalse(self.ctl.expand_thinking)
        self.assertIn("expanded_thinking", self.ctl.snapshot())

    def test_live_keys_are_promoted_when_the_turn_finishes(self):
        """進行中用 p#N 當鍵；寫進對話後要接到真正的 ts，不然會自己收起來。"""
        self.ctl.toggle_thinking_block("p#0")
        self.ctl.conv.add_assistant("qwen", "Q", "答案", True)
        ts = self.ctl.conv.messages[-1]["ts"]
        self.ctl._promote_thinking_keys()
        self.assertEqual(self.ctl.expanded_thinking, {f"{ts:.6f}#0"})

    def test_promotion_drops_live_keys_when_nothing_was_written(self):
        self.ctl.toggle_thinking_block("p#0")
        self.ctl._promote_thinking_keys()
        self.assertEqual(self.ctl.expanded_thinking, set())


class AskUserTest(unittest.TestCase):
    """問使用者會擋住回合，所以「一定要能自己走下去」比什麼都重要（R-H25）。"""

    def setUp(self):
        self.ctl = make_controller({})

    def _ask_in_background(self, timeout=5.0, options=("甲", "乙")):
        box = {}
        thread = threading.Thread(
            target=lambda: box.update(
                answer=self.ctl.ask_user("要哪一個？", list(options), timeout)),
            daemon=True)
        thread.start()
        deadline = time.time() + 3
        while time.time() < deadline and not self.ctl.pending_question:
            time.sleep(0.01)
        return box, thread

    def test_an_answer_unblocks_the_turn(self):
        box, thread = self._ask_in_background()
        self.assertTrue(self.ctl.answer_question("乙"))
        thread.join(timeout=3)
        self.assertEqual(box["answer"], "乙")
        self.assertIsNone(self.ctl.pending_question, "答完就不該還在等")

    def test_typing_anything_counts_as_the_answer(self):
        """浮層只是快捷方式；不想選就直接打字，不必先關掉它。"""
        box, thread = self._ask_in_background()
        self.ctl.handle_input("我要打別的字")
        thread.join(timeout=3)
        self.assertEqual(box["answer"], "我要打別的字")

    def test_a_slash_command_while_asking_is_still_the_answer(self):
        """等答案時連 /help 都是答案——不然使用者會以為指令壞了。"""
        box, thread = self._ask_in_background()
        self.ctl.handle_input("/help")
        thread.join(timeout=3)
        self.assertEqual(box["answer"], "/help")

    def test_timeout_lets_the_turn_continue(self):
        """把回合永遠掛在那裡比猜錯還糟。"""
        answer = self.ctl.ask_user("沒人會回答", [], 1.0)
        self.assertIn("逾時", answer)
        self.assertIn("假設", answer, "要告訴模型接下來怎麼辦")

    def test_no_answer_pending_means_input_flows_normally(self):
        self.assertFalse(self.ctl.answer_question("一般訊息"))

    def test_the_view_is_told_to_open_and_close(self):
        box, thread = self._ask_in_background()
        kinds = [k for k, _ in self.ctl.take_view_requests()]
        self.assertIn("ask", kinds)
        self.ctl.answer_question("甲")
        thread.join(timeout=3)
        self.assertIn("ask_done", [k for k, _ in self.ctl.take_view_requests()])


if __name__ == "__main__":
    unittest.main()
