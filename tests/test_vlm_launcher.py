"""mlx_vlm.server 啟動器：RMSNorm 慣例偵測與參數轉發。

這支 launcher 平常是由 mlx-vlm 的 venv 執行的，但判斷邏輯本身不需要 mlx，
所以這裡測得到；真的要讀權重的那一段在沒有 mlx 時回 None，不會炸。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ccb.chat import vlm_launcher


class ModelPathFromArgvTest(unittest.TestCase):
    def test_space_separated_form(self):
        got = vlm_launcher._model_path_from_argv(
            ["--model", "/tmp/w", "--port", "8766"])
        self.assertEqual(got, Path("/tmp/w"))

    def test_equals_form(self):
        got = vlm_launcher._model_path_from_argv(["--model=/tmp/w", "--port", "1"])
        self.assertEqual(got, Path("/tmp/w"))

    def test_missing_model_flag(self):
        self.assertIsNone(vlm_launcher._model_path_from_argv(["--port", "8766"]))

    def test_dangling_model_flag_does_not_crash(self):
        """`--model` 是最後一個參數時不能 IndexError。"""
        self.assertIsNone(vlm_launcher._model_path_from_argv(["--port", "1", "--model"]))


class RMSNormVerdictTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ccb-vlm-launcher-")
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def _write_config(self, payload: dict) -> None:
        (self.root / "config.json").write_text(
            json.dumps(payload), encoding="utf-8")

    def test_other_architectures_are_left_alone(self):
        """27B 走的是 qwen3_5，絕對不能被這個 patch 碰到。"""
        self._write_config({"model_type": "qwen3_5"})
        self.assertIsNone(vlm_launcher._needs_uncentered_rmsnorm(self.root))

    def test_missing_config_is_not_an_error(self):
        self.assertIsNone(vlm_launcher._needs_uncentered_rmsnorm(self.root))

    def test_unreadable_config_is_not_an_error(self):
        (self.root / "config.json").write_text("{ not json", encoding="utf-8")
        self.assertIsNone(vlm_launcher._needs_uncentered_rmsnorm(self.root))

    def test_qwen4_exp_without_readable_weights_falls_back(self):
        """判斷不出來時沿用上游行為，不要亂 patch。"""
        self._write_config({"model_type": "qwen4_exp"})
        self.assertIsNone(vlm_launcher._needs_uncentered_rmsnorm(self.root))

    def test_threshold_sits_between_the_two_conventions(self):
        """2026-08-30 兩份權重的帶號 mean 實測：未 center +0.9108、已 center -0.0892。"""
        self.assertLess(vlm_launcher._CENTERED_MAX_MEAN, 0.9108)
        self.assertGreater(vlm_launcher._CENTERED_MAX_MEAN, -0.0892)

    def test_gated_norms_are_excluded_from_sampling(self):
        """linear_attn.norm 是 Qwen4ExpRMSNormGated，兩份權重都是 +1.002，
        跟慣例無關。混進來就會把已 center 的權重誤判成未 center。"""
        sufs = vlm_launcher._CENTERED_NORM_SUFFIXES
        self.assertFalse("linear_attn.norm.weight".endswith(sufs))
        for name in ("q_norm.weight", "k_norm.weight", "hc_norm.weight",
                     "norm_conv.weight"):
            with self.subTest(name=name):
                self.assertTrue(name.endswith(sufs), f"{name} 應該要被取樣")


if __name__ == "__main__":
    unittest.main()
