"""路徑與設定。

設定分兩層：
  1. DEFAULTS（程式內建預設值）
  2. 專案內 .ai-shared/config.json（存在的話覆寫預設值）

所有「這個檔案在哪裡」的問題都應該問這個模組，不要在別處硬寫路徑。
"""

from __future__ import annotations

import json
from pathlib import Path

# ---------------------------------------------------------------- 全域常數

HOME = Path.home()
CODEX_HOME = HOME / ".codex"                           # Codex 家目錄（含生成圖）
CLAUDE_PROJECTS_DIR = HOME / ".claude" / "projects"   # Claude Code 對話紀錄
CODEX_SESSIONS_DIR = CODEX_HOME / "sessions"          # Codex 對話紀錄
CODEX_GENERATED_IMAGES_DIR = CODEX_HOME / "generated_images"  # Codex 生成的圖

SHARED_DIR_NAME = ".ai-shared"                        # 專案內共享目錄名稱

DEFAULTS = {
    # 預設模型；None 表示交給 CLI 自己的預設值。
    # 例：claude_model = "opus" / "sonnet"、codex_model = "gpt-5-codex"
    "claude_model": None,
    "codex_model": None,
    "qwen_model": "Qwen3.8-27B",

    # 本機 Qwen（MLX）後端。ccb 會在第一次選用 Qwen 時啟動一個只綁
    # 127.0.0.1 的 mlx_lm server；離開 ccb 時自動關閉。路徑可在
    # .ai-shared/config.json 覆寫，預設值對應本機常用的 LLM 目錄。
    "qwen_model_path": str(HOME / "Desktop" / "LLM類" / "LLM" / "Qwen3.8-27B"),
    "qwen_python": str(HOME / "Desktop" / "LLM類" / "mlx-lm" / "bin" / "python"),
    "qwen_base_url": "http://127.0.0.1:8766",
    "qwen_auto_start": True,
    "qwen_start_timeout": 180,
    # 防止長時間不停生成：預設關閉 thinking。max_tokens 是「單次模型呼叫」
    # 的上限——開了工具層之後一個回合會呼叫模型很多次，所以這裡放到 2048
    # 才夠寫完一段有內容的回答或一個完整的 write_file 內容。
    "qwen_enable_thinking": False,
    "qwen_max_tokens": 2048,
    "qwen_temperature": 0.7,
    "qwen_top_p": 0.95,
    "qwen_top_k": 20,
    # Qwen HTTP 後端無原生 session，因此每回合重帶近期完整對話；以字元
    # 做保守上限，避免意外超過模型 262K token context。
    "qwen_history_chars": 240000,
    # 附加在系統提示詞最後的自訂指示（空字串 = 不附加）。
    # 身分、工具規範、環境、專案記憶由 ccb/agent/prompt.py 自動組裝，
    # 這裡只放「這個專案特別想叮嚀 Qwen 的事」。
    "qwen_system_prompt": "",

    # ---- 本機 Qwen 的工具層 / harness（ccb/agent/）------------------
    # 關掉就退回純對話模式（只會聊天，不會讀檔改檔）
    "qwen_tools": True,
    # read-only（只讀）/ workspace-write（可在專案內寫檔與執行指令，預設）
    # / full-access（解除路徑邊界與危險指令攔截，等同把 shell 交給模型）
    "qwen_permission": "workspace-write",
    # 預設離線——這是「對話不離開這台 Mac」承諾的一部分。開啟後 curl / git
    # clone / pip install 等網路指令才會被放行。
    "qwen_allow_network": False,
    # 只開放這幾個工具（空清單 = 權限允許的全部）
    "qwen_tool_names": [],
    # 專案自訂的指令黑名單（正規表示式，會疊在內建規則之上）
    "qwen_bash_denylist": [],
    # 額外的**唯讀**根目錄。要問「另一個資料夾裡那份文件在說什麼」時很需要，
    # 但只放寬讀取——寫入永遠只能在專案內。也可在對話中用 /scope 臨時加。
    "qwen_extra_roots": [],
    # 是否把專案根的 CLAUDE.md / AGENTS.md / QWEN.md 載入系統提示詞
    "qwen_project_memory": True,
    # 一個回合最多幾輪「模型→工具→模型」；最後一輪會關掉工具逼出最終答案
    "qwen_max_iterations": 12,
    # 一個回合的牆鐘上限（秒）
    "qwen_turn_timeout": 900,
    # 單次工具結果回給模型的字元上限（超過取頭尾）
    "qwen_tool_output_chars": 20000,
    # 一個回合所有工具結果加總的字元預算
    "qwen_tool_budget_chars": 120000,
    # run_bash 的預設逾時秒數（模型可在參數裡調低，上限 600）
    "qwen_bash_timeout": 120,

    # 單則訊息寫入交接檔的長度上限（字元），超過會截斷
    "max_msg_chars": 2000,

    # HANDOFF.md 超過此大小（KB）時觸發輪替，舊段落移到 archive/
    "max_handoff_kb": 64,

    # 輪替後保留最近段落的大小（KB）
    "keep_recent_kb": 32,

    # chat/tui 的預設權限。互動版 claude/codex 靠「逐一批准」才能安全地改檔，
    # 但這裡是自動化模式（無批准關卡），故做成可調的預設。貼近原生「能在這個
    # 資料夾裡做事」的體驗；要最保守可改回 "default" / "read-only"。
    "claude_permission": "acceptEdits",     # default / acceptEdits / bypassPermissions
    "codex_sandbox": "workspace-write",     # read-only / workspace-write / danger-full-access

    # /compact 與 /recap 的摘要器 -----------------------------------
    # 用便宜快的模型就夠：摘要不需要推理，需要的是忠實。
    # "auto"＝本機 Qwen 服務已經載入好就用它（免費、離線、不動 Max 額度），
    # 否則退回 Claude haiku。刻意不為了摘要去載 52 GB 權重——那要等好幾分鐘。
    "compact_backend": "auto",            # auto / claude / codex / qwen
    "compact_model": "haiku",             # 空字串 = 該後端預設
    "compact_keep_recent": 6,             # 壓縮後保留最近幾則原文

    # ccb tui ---------------------------------------------------------
    # 滑鼠滾輪捕捉。預設 false——開啟後終端機的左鍵會被程式吃掉，
    # 就無法用滑鼠框選複製了。要捲動可用 PgUp/PgDn，要複製可用 /copy。
    "tui_mouse": False,
    # 啟動時先顯示「在哪個資料夾、用哪個 AI、要接哪個對話」的畫面。
    # 設 false（或 ccb tui --no-splash）就沿用舊行為：直接載入最近的對話。
    "tui_startup": True,

    # ccb chat「自動」模式的路由設定 --------------------------------
    # 分類用的模型（快又便宜；空字串 = 交給 claude CLI 預設）
    "router_model": "haiku",
    # 意圖類別 → 後端與模型。分類器會把訊息歸到其中一個 key。
    "routes": {
        "find_files": {"backend": "claude", "model": "sonnet"},  # 找檔案 → Sonnet
        "image":      {"backend": "codex",  "model": ""},        # 生圖/海報 → Codex
        "code":       {"backend": "codex",  "model": ""},        # 寫程式/重構 → Codex
        "general":    {"backend": "claude", "model": ""},        # 其他 → Claude 預設
    },
}


# ---------------------------------------------------------------- 專案定位

def find_root(start: Path | None = None) -> Path:
    """從 start（預設目前目錄）往上找含 .ai-shared/ 的目錄當專案根。

    找不到就回傳 start 本身（讓 `ccb init` 可以在任何地方執行）。
    """
    start = Path(start).resolve() if start else Path.cwd().resolve()
    for candidate in [start, *start.parents]:
        if (candidate / SHARED_DIR_NAME).is_dir():
            return candidate
    return start


class Project:
    """一個專案的所有路徑與設定的單一入口。"""

    def __init__(self, root: Path | None = None):
        self.root = find_root(root)
        self.shared_dir = self.root / SHARED_DIR_NAME
        self.handoff_file = self.shared_dir / "HANDOFF.md"
        self.state_file = self.shared_dir / "state.json"
        self.config_file = self.shared_dir / "config.json"
        self.archive_dir = self.shared_dir / "archive"

    # -------------------------------------------------------- 設定

    @property
    def config(self) -> dict:
        """DEFAULTS 疊上專案 config.json 後的有效設定。"""
        merged = dict(DEFAULTS)
        if self.config_file.is_file():
            try:
                loaded = json.loads(self.config_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):     # 合法 JSON 但非物件（42/[..]/"x"）→ 忽略
                    merged.update(loaded)
            except (json.JSONDecodeError, OSError, ValueError):
                pass  # 設定檔壞掉時退回預設值，不讓整個工具掛掉
        return merged

    def is_initialized(self) -> bool:
        return self.shared_dir.is_dir()

    # -------------------------------------------------------- 同步狀態（水位線）

    def load_state(self) -> dict:
        """state.json：記錄每個來源檔案已讀到第幾行，避免重複匯入。"""
        if self.state_file.is_file():
            try:
                return json.loads(self.state_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                pass
        return {"sources": {}}

    def save_state(self, state: dict) -> None:
        self.state_file.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
