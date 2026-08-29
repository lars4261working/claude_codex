"""TuiController 狀態機測試（不含 curses，用假後端，不呼叫真實模型）。"""

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.chat.engine as engine_mod
from ccb import imagejobs
import ccb.chat.controller as controller_mod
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


def terminal_snapshot(job_id: str, error: str = "runner failed"):
    now = time.time()
    return imagejobs.ImageJobSnapshot(
        id=job_id, mode="generate", prompt_summary=job_id, source_count=0,
        state=imagejobs.FAILED, queue_position=None, submitted_at=now,
        started_at=now, finished_at=now, updated_at=now, elapsed=0.1,
        step=None, total=None, output=None, error=error,
        cancel_requested=False)


class ControllerTest(unittest.TestCase):
    def test_direct_job_preview_is_copied_into_clickable_tui_state(self):
        ctl = make_controller({"claude": make_fake(), "codex": make_fake()})
        source = ctl.project.root / "runner-step.png"
        source.write_bytes(b"\x89PNG\r\n\x1a\nstep-IEND\xaeB`\x82")
        now = time.time()
        snapshot = imagejobs.ImageJobSnapshot(
            id="img-012345abcdef", mode="fill", prompt_summary="局部重繪",
            source_count=1, state=imagejobs.RUNNING, queue_position=0,
            submitted_at=now - 1, started_at=now - 0.5,
            finished_at=None, updated_at=now, elapsed=0.5,
            step=2, total=20, output=None, error=None,
            cancel_requested=False, preview_path=str(source),
            preview_step=2, preview_total=20, preview_seq=1)
        ctl._image_job_owned.append(snapshot.id)
        ctl._image_job_ids.add(snapshot.id)
        ctl._publish_image_preview(ctl.conv, snapshot)

        preview = ctl.snapshot()["image_preview"]
        self.assertEqual(preview["step"], 2)
        self.assertNotIn(str(source), str(preview))
        self.assertTrue(ctl.image_abspath(preview["image"]).is_file())

    def test_preview_event_updates_transient_pending_state_only(self):
        ctl = make_controller({"claude": make_fake(), "codex": make_fake()})
        ctl.pending = {"backend": "qwen", "model": "Q", "text": "",
                       "activities": [], "images": [], "parts": [],
                       "route": None}
        payload = {"image": "c/.previews/img-012345abcdef.png",
                   "job_id": "img-012345abcdef", "seq": 2,
                   "step": 2, "total": 8}
        ctl._emit({"type": "image_preview", "payload": payload})
        self.assertEqual(ctl.pending["preview"], payload)
        self.assertEqual(ctl.pending["images"], [])
        self.assertEqual(ctl.pending["parts"], [])

    def test_ephemeral_status_updates_busy_line_without_becoming_activity(self):
        ctl = make_controller({"claude": make_fake(), "codex": make_fake()})
        ctl.pending = {"backend": "qwen", "model": "Q", "text": "",
                       "activities": [], "images": [], "parts": [],
                       "route": None}
        ctl._emit({"type": "status", "payload": "改圖 3/8 步"})
        self.assertEqual(ctl.status, "改圖 3/8 步")
        self.assertEqual(ctl.pending["activities"], [])
        self.assertEqual(ctl.pending["parts"], [])
        self.assertLessEqual(ctl.snapshot()["progress_age"], 1)

    def test_agent_status_projects_journal_without_persisting_as_activity(self):
        ctl = make_controller({"claude": make_fake(), "codex": make_fake()})
        ctl.busy = True
        ctl.pending = {"backend": "qwen", "model": "Q", "text": "",
                       "activities": [], "images": [], "parts": [],
                       "route": None}
        payload = {
            "phase": "research", "outcome": "running",
            "current_subgoal": "read the target",
            "counters": {"model_rounds": 2, "tool_calls": 4},
            "evidence": {"verified": 1},
            "pending": {"calls": ["call-1"], "workers": []},
        }
        ctl._emit({"type": "agent_status", "payload": payload})
        self.assertEqual(ctl.snapshot()["live_agent_status"], payload)
        self.assertIn("research", ctl.status)
        self.assertIn("模型 2 輪", ctl.status)
        self.assertEqual(ctl.pending["activities"], [])
        self.assertTrue(any("journal 投影" in line for line in ctl.status_lines()))

    def test_backend_status_is_not_saved_in_the_conversation(self):
        qwen = make_fake(
            reply="完成",
            events=[("status", "圖片工作 img-test：3/8 步")],
        )
        ctl = make_controller({"claude": make_fake(), "codex": make_fake(),
                               "qwen": qwen})
        ctl.mode = "qwen"
        ctl.submit("處理這張圖")
        wait_idle(ctl)
        assistant = ctl.conv.messages[-1]
        self.assertEqual(assistant["text"], "完成")
        self.assertNotIn("3/8 步", str(assistant.get("activities") or []))
        self.assertNotIn("3/8 步", str(assistant.get("parts") or []))

    def test_final_text_corrections_reconcile_parts_without_losing_activities(self):
        parts = [
            {"t": "text", "v": "先看 https://guess.example/"},
            {"t": "act", "v": "read_webpage"},
            {"t": "text", "v": "結論"},
        ]
        engine_mod._reconcile_text_parts(
            parts, "先看 （未讀來源連結已移除）結論\n\n來源：S1")
        self.assertEqual("".join(p["v"] for p in parts if p["t"] == "text"),
                         "先看 （未讀來源連結已移除）結論\n\n來源：S1")
        self.assertEqual([p["t"] for p in parts], ["text", "act", "text"])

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

    def test_background_failure_leaves_a_visible_notice_after_busy_clears(self):
        ctl = make_controller({"claude": make_fake(raise_exc=True),
                               "codex": make_fake()})
        ctl.mode = "claude"
        ctl.submit("觸發假錯誤")
        wait_idle(ctl)
        self.assertFalse(ctl.busy)
        notices = ctl.take_notices()
        self.assertTrue(any("回合失敗" in item and "RuntimeError" in item
                            for item in notices))

    def test_commands_switch_mode_and_model(self):
        ctl = make_controller({"claude": make_fake(), "codex": make_fake()})
        ctl.handle_input("/codex")
        self.assertEqual(ctl.mode, "codex")
        ctl.handle_input("/model gpt-5")
        self.assertEqual(ctl.model, "gpt-5")
        ctl.handle_input("/auto")
        self.assertEqual(ctl.mode, "auto")

    def test_qwen_options_carry_the_selected_weight_variant(self):
        """後端拿到的是 cfg 的白名單子集。漏掉權重版本的話 UI 選什麼都沒用——
        後端只看得到 original，於是不管選了哪一版都載入原檔。"""
        from ccb.chat.backends import _model_variant, _qwen_model_path
        qwen = make_fake(reply="本機回覆", session_id=None)
        ctl = make_controller({"claude": make_fake(), "codex": make_fake(),
                               "qwen": qwen})
        weights = Path(ctl.project.root) / "picked-weights"
        weights.mkdir()
        ctl.project.update_config({"qwen_model_variant": "mlx_6bit",
                                   "qwen_mlx_6bit_path": str(weights)})
        ctl.handle_input("/qwen")
        ctl.submit("嗨")
        wait_idle(ctl)

        opts = qwen.last_call["options"]["qwen"]
        self.assertEqual(_model_variant(opts), "mlx_6bit",
                         "白名單漏帶 qwen_model_variant")
        self.assertEqual(_qwen_model_path(opts), weights,
                         "白名單漏帶該版本的權重路徑")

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
        # 名稱跟著權重版本走，不是寫死字串（見 backends.VARIANT_DISPLAY）
        from ccb.chat.backends import variant_model_name
        self.assertEqual(call["model"], variant_model_name(ctl.project.config))
        # 新訊息原樣送出；歷史改以 role 訊息放在 options（工具迴圈需要真 role 結構）
        self.assertEqual(call["prompt"], "請繼續")
        history = call["options"]["qwen"]["history"]
        self.assertIn("之前貼的文件", "".join(m["content"] for m in history))
        self.assertTrue(call["options"]["qwen"]["history_has_other_ai"])
        self.assertIn("qwen_model_path", call["options"]["qwen"])
        self.assertFalse(call["options"]["qwen"]["qwen_enable_thinking"])
        for key in ("qwen_writable_workers", "qwen_worker_max_workers",
                    "qwen_worker_patch_chars", "qwen_worker_result_chars",
                    "qwen_worker_timeout", "qwen_worker_request_concurrency",
                    "qwen_worker_stop_join_timeout"):
            self.assertIn(key, call["options"]["qwen"])
        self.assertTrue(call["options"]["qwen"]["qwen_writable_workers"])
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
        # Qwen 那幾項列的是權重版本；被標 ● 的那一項要跟實際會載入的一致
        from ccb.chat.backends import variant_model_name
        expected = variant_model_name(ctl.project.config)
        current = [l for l in labels if l.startswith("●")]
        self.assertEqual(len(current), 1, labels)
        self.assertIn(expected, current[0])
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

    def test_activity_window_navigation_keeps_record_expanded(self):
        key = "1.000000#a0"
        self.ctl.toggle_thinking_block(key)
        self.ctl.toggle_thinking_block(f"window:32768:{key}")
        self.assertIn(key, self.ctl.expanded_thinking)
        self.assertEqual(self.ctl.activity_windows[key], 32768)
        self.ctl.toggle_thinking_block(key)
        self.assertNotIn(key, self.ctl.expanded_thinking)
        self.assertNotIn(key, self.ctl.activity_windows)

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
        self.assertEqual(self.ctl.conv.messages[-1]["role"], "user")
        self.assertEqual(self.ctl.conv.messages[-1]["text"], "乙",
                         "使用者的回答要留在對話畫面，不能只當 toast")

    def test_answer_remains_between_the_original_prompt_and_final_reply(self):
        """跑完整個 engine，鎖住 save/answer/final-save 的訊息順序。"""
        class AskingBackend:
            name = "asking"

            def stop(self):
                pass

            def run(self, prompt, model, session_id, cwd, options, on_event):
                answer = options["qwen"]["ask"]("要寫去哪裡？", [], 5.0)
                text = f"收到：{answer}"
                on_event("delta", text)
                return {
                    "text": text, "session_id": None, "ok": True,
                    "error": None, "activities": [], "images": [],
                    "usage": {}, "rate_limit": {}, "completion": {},
                    "resume_failed": False,
                }

        ctl = make_controller({"qwen": AskingBackend})
        ctl.mode = "qwen"
        self.assertTrue(ctl.submit("請建立介紹文件"))
        deadline = time.time() + 3
        while time.time() < deadline and not ctl.pending_question:
            time.sleep(0.01)
        self.assertIsNotNone(ctl.pending_question)
        self.assertTrue(ctl.answer_question("存到專案內"))
        wait_idle(ctl)

        self.assertEqual(
            [(item["role"], item["text"]) for item in ctl.conv.messages],
            [("user", "請建立介紹文件"),
             ("user", "存到專案內"),
             ("assistant", "收到：存到專案內")],
        )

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


class ImageJobControllerTest(unittest.TestCase):
    def setUp(self):
        imagejobs.reset_default_manager_for_tests(timeout=2)
        self.ctl = make_controller({"claude": make_fake(), "codex": make_fake()})
        self.ctl.project.update_config({"image_unload_qwen": False})

    def tearDown(self):
        imagejobs.reset_default_manager_for_tests(timeout=2)

    def test_image_command_persists_terminal_pair_and_exposes_jobs(self):
        output = self.ctl.project.root / "fake-image.png"

        def fake_generate(cfg, prompt, **kwargs):
            kwargs["on_progress"](1, 2, 0.1)
            kwargs["on_progress"](2, 2, 0.2)
            output.write_bytes(b"png")
            return output, None

        with mock.patch.object(controller_mod.imagegen, "generate",
                               side_effect=fake_generate):
            self.ctl.handle_input("/image 一隻測試貓")
            wait_idle(self.ctl)

        self.assertEqual(self.ctl.conv.messages[-2]["text"], "/image 一隻測試貓")
        self.assertTrue(self.ctl.conv.messages[-1]["ok"])
        self.assertTrue(self.ctl.conv.messages[-1].get("images"))
        lines = self.ctl.image_job_lines()
        self.assertTrue(any("完成" in line and "2/2" in line for line in lines))
        self.ctl.handle_input("/jobs")
        self.assertTrue(any("img-" in note for note in self.ctl.notices))

    def test_inpaint_command_routes_source_mask_and_exposes_preview(self):
        source = self.ctl.project.root / "source image.png"
        mask = self.ctl.project.root / "mask image.png"
        preview = self.ctl.project.root / "preview.png"
        output = self.ctl.project.root / "filled.png"
        source.write_bytes(b"source")
        mask.write_bytes(b"mask")

        def fake_fill(cfg, prompt, received_source, received_mask, **kwargs):
            self.assertEqual(received_source, source.resolve())
            self.assertEqual(received_mask, mask.resolve())
            preview.write_bytes(b"\x89PNG\r\n\x1a\npreview"
                                b"\x00\x00\x00\x00IEND\xaeB\x60\x82")
            kwargs["on_preview"](preview, 2, 20, 0.2)
            kwargs["on_progress"](2, 20, 0.2)
            output.write_bytes(b"filled")
            return output, None

        command = (f'/inpaint "{source}" "{mask}" -- '
                   "只把裙子改成黑色直筒長褲")
        with mock.patch.object(controller_mod.imagegen, "fill",
                               side_effect=fake_fill):
            self.ctl.handle_input(command)
            wait_idle(self.ctl)

        job = imagejobs.default_manager().list()[0]
        self.assertEqual(job.mode, "fill")
        self.assertEqual(job.preview_step, 2)
        self.assertEqual(job.preview_path, str(preview.resolve()))
        lines = self.ctl.image_job_lines()
        self.assertTrue(any("fill" in line and "預覽 2/20" in line
                            and str(preview.resolve()) in line for line in lines))
        self.assertTrue(self.ctl.conv.messages[-1]["ok"])
        self.assertEqual(self.ctl.conv.messages[-1]["model"],
                         "Qwen-Image-Edit-2511 (latent mask)")
        self.assertIn("/inpaint", self.ctl.conv.messages[-2]["text"])

    def test_inpaint_syntax_error_does_not_submit_a_job(self):
        self.ctl.handle_input("/inpaint only-one-path")
        self.assertTrue(any("用法：/inpaint" in note for note in self.ctl.notices))
        self.assertEqual(imagejobs.default_manager().list(), [])

    def test_stop_cancels_exact_running_job_after_cleanup(self):
        started = threading.Event()
        cleaned = threading.Event()

        def fake_generate(cfg, prompt, **kwargs):
            started.set()
            while not kwargs["should_stop"]():
                time.sleep(0.005)
            cleaned.set()
            return None, imagejobs.USER_STOPPED_ERROR

        with mock.patch.object(controller_mod.imagegen, "generate",
                               side_effect=fake_generate):
            self.ctl.generate_image("會被停止")
            self.assertTrue(started.wait(1))
            job_id = next(iter(self.ctl._image_job_ids))
            self.ctl.handle_input("/stop")
            wait_idle(self.ctl)

        self.assertTrue(cleaned.is_set())
        snapshot = imagejobs.default_manager().get(job_id)
        self.assertEqual(snapshot.state, imagejobs.CANCELLED)
        self.assertFalse(self.ctl.conv.messages[-1]["ok"])
        self.assertIn("停止", self.ctl.conv.messages[-1]["error"])

    def test_cancel_can_remove_a_specific_queued_job(self):
        release = threading.Event()
        first_started = threading.Event()
        calls: list[str] = []

        def fake_generate(cfg, prompt, **kwargs):
            calls.append(prompt)
            if prompt == "第一張":
                first_started.set()
                while not release.wait(0.005):
                    if kwargs["should_stop"]():
                        return None, imagejobs.USER_STOPPED_ERROR
            path = self.ctl.project.root / f"{prompt}.png"
            path.write_bytes(b"png")
            return path, None

        with mock.patch.object(controller_mod.imagegen, "generate",
                               side_effect=fake_generate):
            self.ctl.generate_image("第一張")
            self.assertTrue(first_started.wait(1))
            self.ctl.generate_image("第二張")
            queued = next(job for job in imagejobs.default_manager().list()
                          if job.prompt_summary == "第二張")
            self.ctl.handle_input(f"/cancel {queued.id}")
            self.assertEqual(imagejobs.default_manager().wait(queued.id, 1).state,
                             imagejobs.CANCELLED)
            release.set()
            wait_idle(self.ctl)
        self.assertEqual(calls, ["第一張"], "取消的 queued runner 不可啟動")

    def test_terminal_persistence_failure_never_strands_busy_state(self):
        output = self.ctl.project.root / "unsaved-image.png"
        before = list(self.ctl.conv.messages)

        def fake_generate(cfg, prompt, **kwargs):
            output.write_bytes(b"png")
            return output, None

        with mock.patch.object(controller_mod.imagegen, "generate",
                               side_effect=fake_generate), \
                mock.patch.object(self.ctl.conv, "save",
                                  side_effect=OSError("disk full")):
            self.ctl.generate_image("不能落盤")
            wait_idle(self.ctl)

        self.assertFalse(self.ctl.busy)
        self.assertFalse(self.ctl._image_job_ids)
        self.assertEqual(self.ctl.conv.messages, before,
                         "未持久化的 terminal pair 不可留在記憶體冒充成功")
        self.assertTrue(any("終態無法保存" in note for note in self.ctl.notices))

    def test_image_copy_failure_is_persisted_as_failure_not_success(self):
        output = self.ctl.project.root / "copy-failed-image.png"

        def fake_generate(cfg, prompt, **kwargs):
            output.write_bytes(b"png")
            return output, None

        with mock.patch.object(controller_mod.imagegen, "generate",
                               side_effect=fake_generate), \
                mock.patch.object(controller_mod, "store_image", return_value=None):
            self.ctl.generate_image("複製會失敗")
            wait_idle(self.ctl)

        message = self.ctl.conv.messages[-1]
        self.assertFalse(message["ok"])
        self.assertFalse(message.get("images"))
        self.assertIn("無法複製", message["error"])
        self.assertFalse(self.ctl.busy)

    def test_concurrent_terminal_callbacks_cannot_rollback_another_pair(self):
        first_entered = threading.Event()
        release_first = threading.Event()
        save_count = 0
        save_lock = threading.Lock()

        def controlled_save():
            nonlocal save_count
            with save_lock:
                save_count += 1
                current = save_count
            if current == 1:
                first_entered.set()
                self.assertTrue(release_first.wait(1))
                raise OSError("first save failed")

        self.ctl._image_job_ids.update({"img-a", "img-b"})
        self.ctl.busy = True
        with mock.patch.object(self.ctl.conv, "save", side_effect=controlled_save):
            first = threading.Thread(target=self.ctl._finalize_image_job,
                                     args=(self.ctl.conv, "A", [],
                                           terminal_snapshot("img-a")))
            second = threading.Thread(target=self.ctl._finalize_image_job,
                                      args=(self.ctl.conv, "B", [],
                                            terminal_snapshot("img-b")))
            first.start()
            self.assertTrue(first_entered.wait(1))
            second.start()
            time.sleep(0.05)
            self.assertEqual(save_count, 1, "second finalizer must wait for the first")
            release_first.set()
            first.join(timeout=2)
            second.join(timeout=2)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual([m["text"] for m in self.ctl.conv.messages
                          if m["role"] == "user"], ["/image B"])
        self.assertEqual(len(self.ctl.conv.messages), 2)
        self.assertFalse(self.ctl.busy)


if __name__ == "__main__":
    unittest.main()
