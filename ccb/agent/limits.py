"""工具層的輸出上限與截斷工具。

所有上限集中在這裡，理由：
  1. 本機 Qwen3.8-27B 的 context 雖大（262K），但**填滿它就會很慢**——
     工具輸出才是 agentic 迴圈裡最容易爆掉的東西，必須主動截斷。
  2. 截斷一定要「看得見」：模型看到 `…（已省略 N 行）…` 才知道要換更精確的
     查詢；靜默截斷會讓模型以為自己看到了全部，做出錯誤結論。

數字參考 Claude Code 的公開行為規格（read 預設 2000 行、grep head_limit 250、
bash 預設 120 秒），再依本機模型的吞吐往下調。
"""

from __future__ import annotations

# ---- 單一工具結果 -------------------------------------------------------
# 一次工具呼叫回給模型的最大字元數（超過取頭尾）
TOOL_RESULT_MAX_CHARS = 20_000

# ---- 一整個回合 ---------------------------------------------------------
# 一個回合裡所有工具結果加總的字元預算；用完就強制收尾，避免無限探索
TURN_TOOL_BUDGET_CHARS = 120_000

# ---- read_file ----------------------------------------------------------
READ_DEFAULT_LINES = 2000        # 不指定 limit 時最多讀幾行
READ_MAX_LINES = 5000            # limit 的硬上限
READ_MAX_LINE_CHARS = 2000       # 單行超過就截斷（避免 minified / 資料檔炸掉）
READ_MAX_FILE_BYTES = 20 * 1024 * 1024   # 超過就拒讀，請模型改用 search_text

# ---- list_dir / glob_files / search_text --------------------------------
LIST_MAX_ENTRIES = 200
GLOB_MAX_RESULTS = 250
GREP_DEFAULT_RESULTS = 100
GREP_MAX_RESULTS = 400
GREP_MAX_LINE_CHARS = 500        # 對齊 ripgrep 的 --max-columns
GREP_MAX_SCAN_BYTES = 5 * 1024 * 1024    # 單檔超過此大小就跳過不掃

# ---- run_bash -----------------------------------------------------------
BASH_DEFAULT_TIMEOUT = 120
BASH_MAX_TIMEOUT = 600
BASH_MAX_OUTPUT_CHARS = 30_000

# ---- 回合內的上下文預算 ------------------------------------------------
# 每輪都會把整串 messages 重送一次，所以工具輸出會被**重複計費**：
# 第 N 輪要送前面 N-1 輪的所有工具結果。不管的話 token 與記憶體都是 O(n²)。
# 超過這個字元數就把較早的工具結果內容清掉（microcompact）。
CONTEXT_BUDGET_CHARS = 80_000
# 一定保留最近幾個工具結果的原文（模型正在用它們推理）
KEEP_RECENT_TOOL_RESULTS = 3
CLEARED_TOOL_RESULT = "（較早的工具結果已清除以節省上下文；需要的話請重新查詢）"
# 清掉之前先濃縮成筆記（R-H21）。只清不留的代價是「材料在半路消失」：回合尾巴
# 要作答時手上什麼都沒有，只好湊字數——R-H20 那次鬼打牆就是這樣來的。
NOTE_PREFIX = "【先前工具結果的重點筆記】\n"
NOTE_MAX_CHARS = 2_000          # 筆記本身的上限（太長就失去壓縮的意義）
SUMMARY_INPUT_MAX_CHARS = 24_000  # 一次餵給摘要的原始素材上限
SUMMARY_MAX_TOKENS = 1_024

# ---- 迴圈 ---------------------------------------------------------------
DEFAULT_MAX_ITERATIONS = 12      # 一個回合最多幾輪「模型→工具→模型」
MAX_ITERATIONS_CEILING = 40
DEFAULT_TURN_TIMEOUT = 900       # 一個回合的牆鐘上限（秒）
MAX_CONSECUTIVE_TOOL_ERRORS = 3  # 連續工具錯誤達此數即熔斷（來自 Claude Code 實務值）
MAX_REPEATED_CALLS = 3           # 同一個 (工具, 參數) 重複到第幾次就拒絕執行
MAX_TEST_REPAIR_CORRECTIONS = 2  # 測試失敗後，模型企圖收尾時最多再給幾次修正輪

# ---- 收尾（最終回答）---------------------------------------------------
# 「收尾」那幾次模型呼叫的獨立 token 預算：關掉工具逼出答案、熔斷、補救、續寫。
# 工具輪只要吐一個 tool call，短得很；收尾這一次要寫的是整篇結論——兩者共用
# 同一個小預算，結果就是答案寫到一半被 max_tokens 砍斷。
FINAL_MAX_TOKENS = 8192
# 回答仍被長度上限砍斷時，自動接續幾次。每次都要重送整串上下文，很貴，
# 所以是個位數；接完還沒寫完就照實告訴使用者。
MAX_CONTINUATIONS = 2
# 續寫時給一點點重複懲罰。會走到續寫，本來就代表模型沒能好好收尾；那一次
# 是純文字（沒有工具、沒有 XML），輕輕推開「逐字重複」很安全。工具輪絕對
# 不能加——`<parameter=` 這種標記本來就會重複出現，懲罰它等於破壞工具呼叫。
CONTINUATION_REPETITION_PENALTY = 1.05
CONTINUATION_REPETITION_CONTEXT = 256

# ---- 退化的重複 ---------------------------------------------------------
# 本機模型接不下去的時候會開始複製貼上同一句話（實測：同一個片語連續七十幾次）。
LOOP_MIN_UNIT = 4          # 重複單位至少幾個字才算（太短會誤傷 --- / 。。。）
LOOP_MIN_REPEATS = 3       # 連續重複幾次才判定為退化
LOOP_MIN_CHARS = 40        # 重複區段總長至少這麼多字才動手
OVERLAP_MIN = 12           # 續寫重打前一段結尾時，重疊多少字才算數
OVERLAP_MAX = 400

# ---- 探索子代理（R-H22）------------------------------------------------
# 「去把 X 讀清楚」交給一個獨立的子代理跑：它燒自己的上下文，回來的只有一段
# 筆記。主迴圈的上下文就不會被原始檔案內容塞爆。角色與工具集取自 claw-code
# 的 `allowed_tools_for_subagent("Explore")`（read_file / glob / grep）。
EXPLORE_TOOLS = ("read_file", "list_dir", "glob_files", "search_text")
EXPLORE_MAX_ITERATIONS = 6       # 比主迴圈短：它只負責查一件事
EXPLORE_TOOL_BUDGET_CHARS = 60_000
EXPLORE_CONTEXT_BUDGET_CHARS = 40_000
EXPLORE_RESULT_MAX_CHARS = 6_000  # 回給上層的筆記上限
EXPLORE_MAX_CALLS = 3            # 一個回合最多派幾次；派太多就失去省上下文的意義
# 子代理的階段性文字會直接顯示給使用者。每則與中止摘要都要有界，避免本來
# 用來解決「完全不知道它做到哪」的訊息反過來把整個對話洗掉。
EXPLORE_PROGRESS_MAX_CHARS = 1_200
EXPLORE_PROGRESS_MAX_ITEMS = 6
EXPLORE_STOP_SUMMARY_MAX_CHARS = 3_000

# ---- 問使用者（R-H25）--------------------------------------------------
ASK_MAX_OPTIONS = 4          # 選項多到要捲動就不是「快速選一個」了
ASK_MAX_PER_TURN = 3         # 一個回合問到第幾次就該自己判斷了
DEFAULT_ASK_TIMEOUT = 300    # 沒人回答時要能自己走下去，不能把回合掛在那裡

# ---- 待辦清單（R-H24）--------------------------------------------------
TODO_MAX_ITEMS = 12          # 超過就不是計畫，是流水帳
TODO_MAX_ITEM_CHARS = 120

# ---- 專案記憶（CLAUDE.md / AGENTS.md）-----------------------------------
MEMORY_MAX_FILE_CHARS = 4_000
MEMORY_MAX_TOTAL_CHARS = 12_000


# 「我做完了」的說法。只收**動作完成**的講法，不收「我看過了」「我知道了」——
# 誤判會變成無謂的多跑一輪。
_CLAIMS = (
    "改好了", "改好囉", "已修改", "已經改", "已更新", "已經更新", "已生成",
    "已經生成", "生好了", "生成好了", "已產生", "已寫入", "已存檔", "已儲存",
    "已完成", "做好了", "弄好了", "處理好了", "已建立", "已刪除",
    "已修復", "修好了", "測試通過", "測試已通過",
)


def claims_action(text: str) -> bool:
    """這段回答有沒有宣稱「我做了某件事」。"""
    body = (text or "").replace(" ", "")
    return any(word in body for word in _CLAIMS)


def clip(text: str, limit: int, unit: str = "字元") -> str:
    """超過 limit 就取頭尾各半，中間插入明確的省略說明。

    只截尾巴會讓模型看不到檔案結尾（例如 traceback 的最後一行才是重點），
    所以頭尾都保留。
    """
    if limit <= 0 or len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    omitted = len(text) - head - tail
    return (text[:head]
            + f"\n\n…（中間省略 {omitted} {unit}；輸出超過 {limit} {unit}上限，"
              f"請縮小查詢範圍或分段讀取）…\n\n"
            + (text[-tail:] if tail else ""))


def squash_repetition(text: str) -> tuple[str, int]:
    """剪掉結尾那段鬼打牆的重複；回傳 (剪過的文字, 原本重複了幾次)。

    找**結尾**最短的那個重複單位：`…A、A、A、A` 會被剪成 `…A、`。只看結尾是
    因為退化一旦開始就不會停，中間出現的重複多半是真的內容（例如表格）。

    沒有重複時回 `(原文, 1)`——呼叫端用「次數 > 1」判斷要不要講一聲。
    """
    if not text:
        return text, 1
    limit = min(len(text) // LOOP_MIN_REPEATS, 400)
    for unit in range(LOOP_MIN_UNIT, limit + 1):
        seg = text[-unit:]
        count = 1
        while text.endswith(seg * (count + 1)):
            count += 1
        if count >= LOOP_MIN_REPEATS and unit * count >= LOOP_MIN_CHARS:
            return text[:-unit * (count - 1)], count
    return text, 1


def strip_overlap(previous: str, addition: str) -> str:
    """續寫回來的文字如果重打了前一段的結尾，把重疊的部分切掉。

    模型看到的是「一則已經結束的 assistant 訊息」，所以它很容易從那句話的開頭
    再寫一次。取**最長**的重疊，短於 OVERLAP_MIN 就不算——那種長度的巧合太常見。
    """
    limit = min(len(previous), len(addition), OVERLAP_MAX)
    for size in range(limit, OVERLAP_MIN - 1, -1):
        if previous.endswith(addition[:size]):
            return addition[size:]
    return addition


def clip_lines(lines: list[str], limit: int) -> tuple[list[str], int]:
    """行數截斷：回傳 (保留的行, 被省略的行數)。保留最前面的行。"""
    if len(lines) <= limit:
        return lines, 0
    return lines[:limit], len(lines) - limit


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024.0
    return f"{n:.1f}GB"
