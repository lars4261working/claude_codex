"""一套預算詞彙（agent-context-budget）。

驗的是 spec 的核心要求：三個預算走**同一個入口**，而且入口一定把「量多少」和
「怎麼量的」一起回傳——精確就說精確，估算一定標成估算，永遠不會把估算講成精確。

不呼叫任何模型：計數器一律是測試自己提供的假物件。
"""

import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent import budget


@dataclass(frozen=True)
class _FakeCount:
    """站在 chat.tokens.TokenCount 的位置，但不需要 tokenizer。"""
    tokens: int
    exact: bool = True
    error: str = ""


def _msgs(*sizes):
    return [{"role": "user", "content": "x" * n} for n in sizes]


# ================================================== 1. 兩條路徑

class MeasureTest(unittest.TestCase):
    def test_without_token_limit_uses_characters_and_is_never_exact(self):
        m = budget.measure("回合", _msgs(100, 200), char_limit=1000)

        self.assertEqual(m.used, 300)
        self.assertEqual(m.limit, 1000)
        self.assertEqual(m.unit, budget.CHARS)
        self.assertFalse(m.exact)
        self.assertIn("估算", m.describe())

    def test_token_limit_with_counter_uses_tokens(self):
        m = budget.measure("回合", _msgs(400), char_limit=1000,
                           token_limit=500, counter=lambda _m: _FakeCount(120))

        self.assertEqual(m.used, 120)
        self.assertEqual(m.limit, 500)
        self.assertEqual(m.unit, budget.TOKENS)
        self.assertTrue(m.exact)
        self.assertIn("精確", m.describe())

    def test_token_limit_without_counter_stays_on_characters(self):
        """沒有計數器就不假裝能數 token。"""
        m = budget.measure("回合", _msgs(400), char_limit=1000, token_limit=500)
        self.assertEqual(m.unit, budget.CHARS)

    def test_counter_without_token_limit_is_not_used(self):
        """使用者沒要求以 token 計價，就不因為環境剛好有 tokenizer 而偷換單位。"""
        called = []

        def _counter(_m):
            called.append(1)
            return _FakeCount(5)

        m = budget.measure("回合", _msgs(400), char_limit=1000, counter=_counter)
        self.assertEqual(m.unit, budget.CHARS)
        self.assertFalse(called)


# ================================================== 2. Fallback 一定可用

class FallbackTest(unittest.TestCase):
    def test_counter_exception_falls_back_and_records_why(self):
        """spec：數不出 token 時回合照走，數字標成估算。"""
        def _boom(_m):
            raise RuntimeError("helper 不在")

        m = budget.measure("回合", _msgs(300), char_limit=1000,
                           token_limit=500, counter=_boom)

        self.assertEqual(m.unit, budget.CHARS)
        self.assertEqual(m.used, 300)
        self.assertFalse(m.exact)
        self.assertIn("helper 不在", m.error)

    def test_counter_returning_garbage_falls_back(self):
        for bad in (None, "120", -5, object()):
            with self.subTest(bad=bad):
                m = budget.measure("回合", _msgs(300), char_limit=1000,
                                   token_limit=500,
                                   counter=lambda _m, b=bad: _FakeCount(b))
                self.assertEqual(m.unit, budget.CHARS)
                self.assertFalse(m.exact)

    def test_inexact_token_count_is_used_but_labelled(self):
        """非阻塞計數還沒算完 → 用它，但明講是估算。"""
        m = budget.measure("回合", _msgs(300), char_limit=1000, token_limit=500,
                           counter=lambda _m: _FakeCount(80, exact=False))

        self.assertEqual(m.unit, budget.TOKENS)
        self.assertEqual(m.used, 80)
        self.assertFalse(m.exact)
        self.assertIn("估算", m.describe())


# ================================================== 3. 判斷翻面要講一次

class DivergenceTest(unittest.TestCase):
    def test_token_over_while_characters_under_is_flagged(self):
        # 字元 300／上限 1000（沒超），token 900／上限 500（超了）
        m = budget.measure("回合上下文", _msgs(300), char_limit=1000,
                           token_limit=500, counter=lambda _m: _FakeCount(900))

        self.assertTrue(m.over)
        self.assertTrue(m.diverged)
        notice = budget.divergence_notice(m)
        self.assertIn("提早", notice)

    def test_token_under_while_characters_over_is_flagged(self):
        m = budget.measure("回合上下文", _msgs(2000), char_limit=1000,
                           token_limit=5000, counter=lambda _m: _FakeCount(100))

        self.assertFalse(m.over)
        self.assertTrue(m.diverged)
        self.assertIn("延後", budget.divergence_notice(m))

    def test_agreeing_units_say_nothing(self):
        m = budget.measure("回合上下文", _msgs(300), char_limit=1000,
                           token_limit=500, counter=lambda _m: _FakeCount(100))
        self.assertFalse(m.diverged)
        self.assertEqual(budget.divergence_notice(m), "")


# ================================================== 4. 哪個界線先到

class NearestTest(unittest.TestCase):
    def test_nearest_is_the_highest_fraction(self):
        a = budget.Measurement("歷史", 500, 1000)           # 50%
        b = budget.Measurement("壓縮", 90, 100, budget.TOKENS)  # 90%
        c = budget.Measurement("回合", 10, 1000)            # 1%

        self.assertIs(budget.nearest([a, b, c]), b)

    def test_zero_limits_are_ignored(self):
        a = budget.Measurement("關掉的", 999, 0)
        b = budget.Measurement("開著的", 1, 1000)
        self.assertIs(budget.nearest([a, b]), b)

    def test_nothing_measurable_returns_none(self):
        self.assertIsNone(budget.nearest([]))
        self.assertIsNone(budget.nearest([budget.Measurement("x", 5, 0)]))


# ================================================== 5. 歷史預算真的收緊

class HistoryBudgetTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ccb-budget-")
        self.addCleanup(self._tmp.cleanup)
        self.chat_dir = Path(self._tmp.name)

    def _conv(self, count=8, size=200):
        from ccb.chat.conversation import Conversation
        messages = []
        for i in range(count):
            messages.append({"role": "user", "text": f"U{i}" + "x" * size})
            messages.append({"role": "assistant", "text": f"A{i}" + "y" * size,
                             "backend": "qwen"})
        return Conversation(self.chat_dir, {"id": "c1", "title": "t",
                                            "messages": messages})

    def test_token_limit_drops_more_than_characters_alone(self):
        conv = self._conv()
        loose = conv.build_messages("qwen", 10_000)

        # 同樣的字元上限，但 token 上限很小 → 一定留得比較少。
        tight = conv.build_messages(
            "qwen", 10_000, token_limit=10,
            counter=lambda msgs: _FakeCount(sum(len(m["content"]) for m in msgs)))

        self.assertGreater(len(loose), len(tight))
        self.assertTrue(tight)

    def test_no_token_limit_is_byte_for_byte_todays_behaviour(self):
        conv = self._conv()
        before = conv.build_messages("qwen", 3_000)
        after = conv.build_messages("qwen", 3_000, token_limit=0, counter=None)
        self.assertEqual(before, after)

    def test_counter_failure_leaves_history_usable(self):
        conv = self._conv()
        def _boom(_m):
            raise RuntimeError("no tokenizer")

        kept = conv.build_messages("qwen", 10_000, token_limit=10, counter=_boom)
        self.assertTrue(kept)


# ================================================== 6. /context 的報告

class ContextReportTest(unittest.TestCase):
    def _report(self, cfg):
        from ccb.chat.commands import _budget_report
        stats = {"tokens": 9_000, "token_exact": True, "chars": 120_000}
        return "\n".join(_budget_report(cfg, stats, 240_000, 50))

    def test_character_mode_says_so_and_points_at_the_token_key(self):
        text = self._report({"auto_compact": False})

        self.assertIn("每回合重帶歷史", text)
        self.assertIn(budget.CHARS, text)
        self.assertIn("qwen_history_tokens", text)
        self.assertIn("最接近的界線", text)

    def test_token_mode_reports_tokens_and_exactness(self):
        text = self._report({"qwen_history_tokens": 10_000,
                             "auto_compact": False})

        self.assertIn("9,000／10,000 tokens", text)
        self.assertIn("精確", text)
        self.assertNotIn("qwen_history_tokens", text)

    def test_nearest_names_the_tighter_of_the_two(self):
        # 歷史 9,000／100,000 = 9%；壓縮觸發點 9,000／(12,000*0.75)=100%
        text = self._report({"qwen_history_tokens": 100_000,
                             "auto_compact": True,
                             "context_window_tokens": 12_000,
                             "auto_compact_at": 0.75})

        self.assertIn("最接近的界線：自動壓縮觸發點", text)


if __name__ == "__main__":
    unittest.main()
