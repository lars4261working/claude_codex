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
    # 本機權重版本。全部由 MLX-VLM 載入，保留相同的工具與看圖能力。
    # MLX 的名稱是 8-bit / 6-bit；K_M 是 GGUF/llama.cpp 的量化命名，不能混用。
    # 前三個是 Qwen3.8-27B 的不同量化；flash_next 是另一顆模型（見下方路徑），
    # 它的上下文預算必須另外收緊，理由見 VARIANT_LIMITS。
    "qwen_model_variant": "original",  # original / mlx_8bit / mlx_6bit / flash_next
    "qwen_mlx_8bit_path": str(
        HOME / "Desktop" / "LLM類" / "LLM" / "Qwen3.8-27B-MLX-8bit"),
    "qwen_mlx_6bit_path": str(
        HOME / "Desktop" / "LLM類" / "LLM" / "Qwen3.8-27B-MLX-6bit"),
    # Qwen3.8-Flash-Next（MoE，512 experts／每 token 啟用 10 個）的 MLX 4-bit
    # 轉換版。載入就吃 96.2 GiB，跟 27B 完全不是同一個量級。
    "qwen_flash_next_path": str(
        HOME / "Desktop" / "LLM類" / "LLM" / "Qwen3.8-Flash-Next-MLX-4bit"),
    # 同一顆模型經 REAP 剪枝成每層 288 個 expert（routing 寬度不變，仍是 top-10）。
    # 常駐 68 GiB 而不是 96.2，在 128 GiB 的機器上多出的餘裕足以開工具。
    # 這份轉換另外修好了原始轉換的兩個缺陷：RMSNorm 已 re-center 成 runtime 期待
    # 的慣例、n-gram 張量已改名對上模組路徑，所以 stock mlx-vlm 就載得起來。
    "qwen_flash_next_reap_path": str(
        HOME / "Desktop" / "LLM類" / "LLM" / "Qwen3.8-Flash-Next-REAP-288-MLX-4bit"),
    "qwen_python": str(HOME / "Desktop" / "LLM類" / "mlx-lm" / "bin" / "python"),
    # Qwen 的推論後端。權重本身是多模態的（Qwen3_5ForConditionalGeneration，
    # 帶 27 層 vision tower），能不能看圖取決於這裡：
    #   "mlx_lm"   文字專用。載入時把視覺塔整個丟掉（models/qwen3_5.py 的
    #              sanitize() 跳過所有 vision_tower / model.visual 權重）。
    #   "mlx_vlm"  文字＋看圖，載完整權重（預設）。OpenAI 端點相容、工具呼叫走
    #              同一顆 qwen3_coder parser，但**思考開關與 model 欄位的意思
    #              不一樣**（見 client.py）。實測 51.4 GB，比 mlx_lm 還小一點。
    "qwen_server": "mlx_vlm",
    "qwen_vlm_python": str(HOME / "Desktop" / "LLM類" / "mlx-vlm" / "bin" / "python"),
    "qwen_base_url": "http://127.0.0.1:8766",
    "qwen_auto_start": True,
    # 精確 context 計數不把 transformers 裝進 ccb；改由上面的 MLX venv 啟動
    # 一個只載 tokenizer 的常駐 helper。失敗時 UI 會明確標成「估算」。
    "qwen_exact_tokens": True,
    "qwen_tokenizer_timeout": 5,
    # mlx_vlm 是開機就把權重預載完才開 /health，所以要給它比 mlx_lm 更長的時間
    "qwen_start_timeout": 600,
    # 防止長時間不停生成：預設關閉 thinking。max_tokens 是「單次模型呼叫」
    # 的上限——開了工具層之後一個回合會呼叫模型很多次，所以這裡放到 2048
    # 才夠寫完一段有內容的回答或一個完整的 write_file 內容。
    # Qwen3.8 有完整的思考模式（tokenizer 的 has_thinking=True，模板用
    # <think>…</think> 包住）。預設關閉是因為 27B 在本機跑思考很慢——
    # 一個 agentic 回合本來就要跑十幾輪，開了會等到天荒地老。
    # 需要看模型怎麼推導時再打開（/settings 或 ⚙ 設定面板）。
    "qwen_enable_thinking": False,
    # 思考強度（只在 enable_thinking 為真時有效）。模板支援 low / medium / xhigh，
    # 預設 xhigh 對本機模型太重，這裡壓到 low。
    "qwen_reasoning_effort": "low",
    # 把模型的思考內容顯示在畫面上（前提是它真的有產生）。
    "qwen_show_thinking": True,
    "qwen_max_tokens": 2048,
    # 「收尾」那幾次模型呼叫的獨立預算：關掉工具逼出答案、熔斷、補救，以及
    # 被長度上限砍斷後的續寫。它們要寫的是整篇結論，不是一個 tool call，所以
    # 不能跟工具輪共用 qwen_max_tokens。這幾次也一律關閉思考——思考與答案
    # 共用同一個 max_tokens，開著等於拿答案的額度去想事情（實際發生過：
    # 130 段思考把 2048 吃光，回答被腰斬）。
    "qwen_final_max_tokens": 8192,
    "qwen_temperature": 0.7,
    "qwen_top_p": 0.95,
    "qwen_top_k": 20,
    # Qwen HTTP 後端無原生 session，因此每回合重帶近期完整對話；以字元
    # 做保守上限，避免意外超過模型 262K token context。
    #
    # 字元是 tokenizer helper 出現之前的保守選擇，現在它是 **fallback**：
    # 下面兩個 token 鍵有設（> 0）時就改以模型自己的 tokenizer 計價，字元上限
    # 退居沒有 tokenizer 環境時的界線。沒設就完全維持既有行為，不需要設定遷移。
    "qwen_history_chars": 240000,
    "qwen_history_tokens": 0,
    # 送進視覺塔之前的長邊上限。手機照片 4032×3024 要付約 11,844 個視覺
    # token，壓到 1536 之後只剩 1,728（-85.4%），而一般截圖上的字還讀得到。
    # 上限以內的圖完全不碰；使用者在訊息裡講「原圖」就這一則不縮。
    "qwen_image_max_edge": 1536,
    # 看過的圖記一段有界描述，追問時用描述代替重附原圖（省掉重複的視覺
    # prefill）。每次替換都會在活動列講出來；問到細節或說「再看一次」時
    # 一律改回附真圖。設成 false 就完全恢復「每次追問都重附原圖」的行為。
    "qwen_vision_digest": True,
    # 本機 Qwen 的 Skill：從 <專案>/.qwen/skills 與 ~/.qwen/skills 讀 SKILL.md，
    # 把指令載進提示詞。**預設關閉**——它會把檔案系統上的文字讀進提示詞，
    # 這個開關該由使用者自己按（MCP connector 當初也是這樣處理的）。
    # Skill 只改變模型讀到什麼，不改變它獲准執行什麼。
    "qwen_skills": False,
    # 空清單 = 用預設的兩個 root；設了就只看設定的那些。
    "qwen_skill_roots": [],
    "qwen_context_tokens": 0,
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
    # Frozen at frontend startup. Switch only after draining the old runtime.
    "job_runtime_mode": "legacy",
    "qwen_tool_registry_mode": "legacy",
    "qwen_process_sandbox": "legacy",
    "qwen_sandbox_provider": "native",
    "qwen_sandbox_image": "localhost/ccb-shell:1",
    "qwen_sandbox_connection": "",
    "model_capabilities_mode": "legacy",
    "model_capability_metadata": "",
    # 預設離線——這是「對話不離開這台 Mac」承諾的一部分。開啟後 curl / git
    # clone / pip install 等網路指令才會被放行。
    "qwen_allow_network": False,
    # 受控的原生網頁搜尋／讀頁／下載。和上面的任意 shell 網路刻意分開：
    # 開這個只允許經過 SSRF、redirect、大小與 MIME 檢查的公開 HTTPS GET，
    # 不會連帶放行 curl、遠端 Git 或套件安裝。預設關閉，維持本機隱私承諾。
    "qwen_web_access": False,
    # 只開放這幾個工具（空清單 = 權限允許的全部）
    "qwen_tool_names": [],
    # 依 chat/read/coding/image 任務只注入必要工具；意圖不明或明確 allowlist 時
    # 保留完整集合。關掉可退回舊版「所有允許工具每回合全量注入」。
    "qwen_dynamic_tools": True,
    # Qwen control plane rollout.  Journal shadowing is safe to enable first;
    # enforcement/escalation/conflict checks stay independently reversible until
    # their trajectory-prefix and retention suites have passed on this project.
    "qwen_trajectory_journal": True,
    "qwen_trajectory_enforce": False,
    # When enforcement is enabled, select a deterministic fraction of turns.
    # 100 preserves the historical meaning of qwen_trajectory_enforce=true;
    # operators lower this during canary rollout.  The independent rollback bit
    # disables active controls but deliberately leaves journal sidecars readable.
    "qwen_trajectory_canary_percent": 100,
    "qwen_control_plane_rollback": False,
    "qwen_status_v2": True,
    "qwen_capability_escalation": False,
    "qwen_conflict_protection": False,
    "qwen_quality_reviewer": False,
    # Raw blobs can contain source, prompts or credentials.  The default trace is
    # metadata + redacted previews; full-local capture is an explicit opt-in.
    "qwen_trace_capture_raw": False,
    "qwen_trace_retention_days": 30,
    "qwen_trace_max_mb": 256,
    "qwen_trace_inline_chars": 2000,
    "qwen_export_default_mode": "concise",
    "qwen_stream_idle_timeout": 120,
    # Local MCP stdio connectors.  Disabled by default because enabling a server
    # executes the user-configured command and that process may access external
    # services independently of qwen_allow_network.  Each server must also carry
    # an explicit per-server tool allowlist; see docs/QWEN38_CCB_FEATURES.md.
    "qwen_mcp_enabled": False,
    "qwen_mcp_discovery_timeout": 10,
    "qwen_mcp_servers": {},
    # 專案自訂的指令黑名單（正規表示式，會疊在內建規則之上）
    "qwen_bash_denylist": [],
    # 額外的**唯讀**根目錄。要問「另一個資料夾裡那份文件在說什麼」時很需要，
    # 但只放寬讀取——寫入永遠只能在專案內。也可在對話中用 /scope 臨時加。
    "qwen_extra_roots": [],
    # 是否把專案根的 CLAUDE.md / AGENTS.md / QWEN.md 載入系統提示詞
    "qwen_project_memory": True,
    # 探索子代理：模型可以把「去把 X 讀清楚」交給一個唯讀子代理，它燒自己的
    # 上下文，回來的只有一段筆記。要看很多檔案才答得出來的問題靠它，主迴圈的
    # 上下文才不會被原始檔案內容塞爆。
    # 模型缺一個只有你知道的資訊時，可以停下來問你（會擋住回合等你回答）
    "qwen_ask_timeout": 300,
    "qwen_explore": True,
    "qwen_explore_iterations": 6,
    # 可寫入子代理（P2）：只接受乾淨 Git worktree，最多兩個互斥 scope，
    # 每個 worker 在 ccb 建立的 detached worktree 裡工作，最後由 parent 驗證 patch。
    # 這裡的數字仍會在執行層做 hard clamp；改 config 不能突破 max=2。
    "qwen_writable_workers": True,
    "qwen_worker_max_workers": 2,
    "qwen_worker_patch_chars": 200000,
    "qwen_worker_result_chars": 300000,
    "qwen_worker_timeout": 900,
    # ccb 排程器與 MLX server 兩層都限制 request concurrency。外部啟動、
    # 無法證明原生 server cap 的服務會保守降成 effective=1。
    "qwen_worker_request_concurrency": 2,
    "qwen_worker_stop_join_timeout": 5,
    # 上下文超標要清掉較早的工具結果時，先叫模型把它們濃縮成一段筆記再清。
    # 關掉就退回「直接清掉」——比較快，但回合尾巴很可能手上已經沒有材料了。
    "qwen_compact_notes": True,
    # full-access 每個回合的第一次 run_bash 要問過使用者。關掉等於回到
    # 「切下去就整段對話敞開」，只在你完全信任這個專案時才關。
    "qwen_full_access_confirm": True,
    # 一個回合最多幾輪「模型→工具→模型」；最後一輪會關掉工具逼出最終答案。
    # 兩份參考實作的**主迴圈都不設上限**（claw-code 是 usize::MAX，claurst 的
    # maxTurns 只用在子代理），輪數上限是 ccb 自己加的保險。但 12 太緊——
    # 使用者跑「啟動這個專案的服務」跑到第 12 輪正要驗證就被切斷。
    # 拉到 20；真正的煞車是牆鐘、工具額度與 /stop，輪數只是最粗的那一道。
    "qwen_max_iterations": 20,
    # 一個回合的牆鐘上限（秒）
    "qwen_turn_timeout": 900,
    # 單次工具結果回給模型的字元上限（超過取頭尾）
    "qwen_tool_output_chars": 20000,
    # 一個回合所有工具結果加總的字元預算
    "qwen_tool_budget_chars": 120000,
    # 一個回合內、每次送給模型的訊息總量上限（字元）。超過就把較早的工具結果
    # 內容清掉。每輪都會重送整串訊息，不管的話 token 與記憶體都是 O(n²)。
    "qwen_context_chars": 80000,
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

    # 雲端後端的思考強度。空字串＝不帶參數，沿用該 CLI 自己的預設（升級 ccb
    # 不會偷偷改變既有行為）。合法值見下面的 CLAUDE_EFFORTS / CODEX_EFFORTS。
    # Qwen 的對應設定是上面的 qwen_reasoning_effort——它不能是空字串，因為
    # chat template 的預設是 xhigh，那對本機 27B 太重。
    "claude_effort": "",
    "codex_effort": "",

    # /compact 與 /recap 的摘要器 -----------------------------------
    # 用便宜快的模型就夠：摘要不需要推理，需要的是忠實。
    # "auto"＝本機 Qwen 服務已經載入好就用它（免費、離線、不動 Max 額度），
    # 否則退回 Claude haiku。刻意不為了摘要去載 52 GB 權重——那要等好幾分鐘。
    "compact_backend": "auto",            # auto / claude / codex / qwen
    "compact_model": "haiku",             # 空字串 = 該後端預設
    "compact_keep_recent": 6,             # 壓縮後保留最近幾則原文
    # 自動壓縮：對話累積到視窗的這個比例就自己壓一次。手動 /compact 的前提是
    # 使用者先注意到，但通常是撞牆了才發現——所以預設要自動。
    "auto_compact": True,
    "auto_compact_at": 0.75,
    # 拿來算「用了幾成」的參考視窗（tokens）。Qwen3.8 標稱 262K，
    # 但本機跑起來真正的瓶頸是記憶體與速度，所以取一個保守值。
    "context_window_tokens": 120000,

    # 本機生圖（mflux + MLX 跑 Qwen-Image-2512）--------------------------
    # 安裝與實測資料在 image_root 的 README.md。1328×1328 一張約 2 分 07 秒、
    # 峰值記憶體 39.3 GB。設 image_root 為空字串就等於關掉這個功能。
    "image_root": str(HOME / "Desktop" / "qwen_2512"),
    "image_model": "mlx-community/Qwen-Image-2512-8bit",
    # Lightning LoRA：8 步就出圖。掛它就一定要 --no-bake-lora 與 --guidance 1.0，
    # 兩個旗標在 imagegen.build_command() 裡是綁在一起的，理由見那個模組的說明。
    "image_lora": ("lightx2v/Qwen-Image-2512-Lightning:"
                   "Qwen-Image-2512-Lightning-8steps-V1.0-bf16.safetensors"),
    "image_steps": 8,
    # 文字／海報類：8 步的筆畫會糊。實測 16 步**不掛 LoRA** 已與 20 步同級。
    "image_text_steps": 16,
    "image_width": 1328,
    "image_height": 1328,
    "image_timeout": 1800,
    # 改圖（Qwen-Image-Edit-2511）。30-step 基礎模型在 1328×1328 實測 2063 秒；
    # 預設改掛 2511 專用的 8-step Lightning LoRA。它是 CFG-distilled，guidance
    # 必須配 1.0；空字串可關掉 LoRA，再把 steps/guidance 設回 30/2.5。
    "image_edit_model": "mlx-community/qwen-image-edit-2511-8bit",
    "image_edit_lora": (
        "lightx2v/Qwen-Image-Edit-2511-Lightning:"
        "Qwen-Image-Edit-2511-Lightning-8steps-V1.0-bf16.safetensors"
    ),
    "image_edit_lora_scale": 1.0,
    "image_edit_steps": 8,
    "image_edit_guidance": 1.0,
    # 仍保留 3600 秒，讓使用者切回 30-step 基礎模型時不會在第 28 步自殺。
    "image_edit_timeout": 3600,
    # 遮罩改圖沿用上面的 Qwen Edit 模型、Lightning、步數、guidance 與 timeout；
    # repo-owned runner 在每個 denoising step 套用 latent mask，不下載另一套模型。
    # mflux 0.19 每個預覽都額外做 full-resolution VAE decode，內建 handler 還會
    # 重建 composite；真機 benchmark 前採 opt-in，避免默默把 30-step 工作拖垮。
    "image_preview_enabled": False,
    # 生圖前先卸載本機 LLM。兩顆 MLX 同時載入是 50+39 GB，塞得下但會互搶記憶體
    # 頻寬（實測慢 61%）。只影響快慢不影響結果，但預設還是讓路。
    "image_unload_qwen": True,

    # ccb tui ---------------------------------------------------------
    # 滑鼠捕捉。預設 true——滾輪可捲動，收合起來的思考可以點一下展開。
    # 代價是終端機的左鍵被程式吃掉，無法直接框選複製；要複製用 /copy
    # （比框選可靠，不會把行號和邊框一起框進去），或按住 Option/Fn/Shift
    # 臨時繞過。要恢復框選就 /mouse 關掉。
    "tui_mouse": True,
    # 啟動時先顯示「在哪個資料夾、用哪個 AI、要接哪個對話」的畫面。
    # 設 false（或 ccb tui --no-splash）就沿用舊行為：直接載入最近的對話。
    "tui_startup": True,

    # ---- /artifact：匯入本機已落地的 Claude Artifact
    # 搜尋根目錄（空清單＝用 artifacts.DEFAULT_ROOTS，也就是互動式 Claude Code
    # 的專案目錄）。那個目錄佈局是另一個程式的內部細節，掃不到就退回給路徑。
    "artifact_roots": [],
    # 單次匯入的字元上限。匯入的文字要跟對話歷史搶 qwen_history_chars 的預算，
    # 不設限的話一份長文件會把它本來要幫忙理解的對話擠掉。
    "artifact_import_chars": 40000,

    # 提示詞設定檔（.ai-shared/prompts/*.md）---------------------------
    # 空字串 = 不套用。用 `ccb prompt import <檔案>` 匯入、`ccb prompt use <名稱>`
    # 啟用，或在對話中用 /prompt 切換。
    # Qwen 會直接進系統提示詞（切換立刻生效）；Claude/Codex 則由
    # `ccb prompt use` 寫進 CLAUDE.md / AGENTS.md 的 ccb:prompt 區塊，
    # 它們**下一個新 session** 才讀得到。
    "prompt_profile": "",

    # ccb chat「自動」模式的路由設定 --------------------------------
    # 誰來做意圖分類：
    #   "claude"  用 router_model（預設 haiku）分類，準但每則訊息都會打一次雲端
    #   "qwen"    用本機模型分類（完全離線，但服務沒載入時會很慢，會自動退回關鍵字）
    #   "keyword" 完全不呼叫模型，只用下面的 keywords 比對（最快、最省、完全離線）
    "router_backend": "claude",
    "router_model": "haiku",

    # 整體取向。套在路由結果之上：
    #   "balanced" 照 routes 表（預設）
    #   "local"    盡量用本機 Qwen（含生圖——本機有 Qwen-Image 了）
    #   "quality"  維持路由的後端，但一律用該後端最強的模型
    #   "fast"     維持路由的後端，但一律用最快最省的模型
    "route_bias": "balanced",

    # 意圖類別 → 後端與模型。分類器會把訊息歸到其中一個 key。
    #   description  給分類器看的說明（改這裡就能改變分類取向）
    #   keywords     關鍵字 fallback（分類器不可用/逾時時用；CJK 用子字串比對，
    #                純 ASCII 用詞邊界）
    # 想新增類別直接加一個 key 就好，分類提示詞與關鍵字表都會自動跟上。
    "routes": {
        "image": {
            # 本機的 Qwen-Image-2512 就會生圖了（`generate_image` 工具），
            # 對話不必離開這台電腦。要 Codex 的 imagegen 就手動 /codex。
            "backend": "qwen", "model": "",
            "description": "要生成或編輯圖片、海報、插圖、logo 等點陣圖",
            "keywords": ["生圖", "生成圖", "畫一", "畫張", "畫個", "海報", "圖片",
                         "插圖", "logo", "poster", "image", "picture", "圖示",
                         "貼圖", "縮圖", "banner", "橫幅", "示意圖", "封面"],
        },
        "local": {
            "backend": "qwen", "model": "",
            "description": "明確要求用本機模型／離線處理，或內容敏感不想送出這台電腦",
            "keywords": ["本機", "離線", "不要上傳", "不要外傳", "隱私", "地端",
                         "local", "offline"],
        },
        "find_files": {
            "backend": "claude", "model": "sonnet",
            "description": "只是要尋找、搜尋、列出檔案或程式碼位置",
            "keywords": ["找檔", "找一下", "搜尋", "在哪", "哪個檔", "哪些檔",
                         "grep", "find file", "search", "locate", "列出",
                         "檔案", "有哪些"],
        },
        "code": {
            "backend": "codex", "model": "",
            "description": "要寫程式、重構、修 bug、寫測試等實作工作",
            "keywords": ["重構", "改一下", "修 bug", "修bug", "實作", "寫一個",
                         "寫個", "函式", "寫測試", "加測試", "跑測試", "單元測試",
                         "refactor", "implement", "fix", "debug"],
        },
        "general": {
            "backend": "claude", "model": "",
            "description": "其他一般問答、討論、規劃",
            "keywords": [],
        },
    },

    # 各後端在 quality / fast 取向下要用的模型（route_bias 用）
    "bias_models": {
        "quality": {"claude": "opus", "codex": "gpt-5.6-codex"},
        "fast": {"claude": "haiku", "codex": "gpt-5"},
    },
}


# 切到某個權重版本時必須一併收緊的上下文預算。只列真的會撞牆的版本；
# 沒列到的版本沿用使用者自己的設定，不去動它。
#
# flash_next 的數字是 2026-08-29 在 M5 Max／128 GB 上實測出來的，不是估算：
# 權重載入後就佔 96.2 GiB，而 Metal 建議上限是 107.5 GiB。context 4,011 tokens
# 時峰值 102.46 GiB、8,010 tokens 時 106.14 GiB（只剩 1.4 GiB），16,000 tokens
# 直接 Metal OOM（kIOGPUCommandBufferCallbackErrorOutOfMemory）。OOM 會讓整個
# server 掛掉而不只是這一回合失敗，所以這裡取「實測過可行的最壞情況」：
# 6,000 的視窗（0.75 觸發壓縮＝4,500）加上最後回合 2,048 的生成上限，最壞
# 約 8,048 tokens，正好落在實測可行的那一點上。
# **只收 context_window_tokens 是不夠的，第一版就是這樣把使用者的機器弄到重開機。**
# 那個值只管自動壓縮的觸發點（對話歷史），agent 迴圈另外吃 qwen_context_chars
# （預設 80,000 字元）、工具結果吃 qwen_tool_budget_chars（預設 400,000 字元），
# 而 qwen_max_iterations=0 是「不限輪數」——三者疊起來，一回合塞進模型的量遠超
# 那個 6,000 的視窗，於是 Metal OOM 到整台機器失去回應。
#
# 工具也一併關掉：光是工具 schema 加系統提示就要好幾千 token，扣掉之後這顆模型
# 在 128 GiB 的機器上已經沒有可用的對話空間。要開工具請自己開，並知道會 OOM。
VARIANT_LIMITS = {
    # REAP-288：常駐 68.46 GiB，比完整版少 28 GiB，餘裕 39.1 GiB，工具可以開。
    # 2026-08-30 在 M5 Max／128 GiB 實測的峰值（Metal 上限 107.5 GiB）：
    #      4,007 tokens →  74.88 GiB       16,004 tokens →  86.47 GiB
    #      8,006 tokens →  78.63 GiB       32,000 tokens → 104.30 GiB（只剩 3 GiB）
    # 取 16,000 的視窗：最壞加上末輪 4,096 的生成約 20K tokens、90 GiB 上下，
    # 留 17 GiB 餘裕。32K 那一點雖然沒 OOM，但餘裕太薄，不拿它當日常上限。
    "flash_next_reap": {
        "context_window_tokens": 16000,
        "qwen_final_max_tokens": 4096,
        # 這一項比全域預設（2048）**大**，而且是刻意的。工具輪跟末輪走的是同一個
        # 記憶體上限（視窗＋一次生成），16,000+4,096 就是上面算過的那 20K；把工具輪
        # 壓到 2,048 並不會省下任何峰值，只會讓開著思考的回合把配額全花在思考上、
        # 答案 0 字元 → finish_reason=length → 觸發續寫，接在一個空開頭後面硬掰。
        # 2026-08-30 實測就是這樣：qwen_max_tokens 還留著 flash_next 的 1024，
        # 一個「這份程式碼有沒有問題」的回合寫出整段自我矛盾的分析。
        "qwen_max_tokens": 4096,
        "qwen_context_chars": 16000,
        "qwen_tool_budget_chars": 80000,
        "qwen_tool_output_chars": 12000,
        "qwen_max_iterations": 16,
    },
    "flash_next": {
        "context_window_tokens": 6000,
        "qwen_final_max_tokens": 2048,
        "qwen_max_tokens": 1024,
        "qwen_context_chars": 8000,        # 下限就是 8,000，再低會被夾回來
        "qwen_tool_budget_chars": 24000,
        "qwen_tool_output_chars": 4000,
        "qwen_max_iterations": 6,          # 0 代表不限輪數，這顆模型不能給
        "qwen_tools": False,
        "qwen_writable_workers": False,
    },
}


# 每個版本的記憶體事實，供切換時的告知使用。**不要把這些鍵混進 VARIANT_LIMITS**：
# 那份 dict 會被原封不動寫進使用者的設定檔，多一個鍵就是多一筆假設定。
#
# 以前這段告知是寫死在 TUI 與網頁各一份的字串，內容是 flash_next 的「96 GiB、
# 只剩 11 GiB、工具與可寫 worker 關閉」。REAP-288 常駐 68 GiB、餘裕 39 GiB、工具
# 是開著的，切到它卻照樣跳那段話——使用者被告知的每一個數字都是錯的。
METAL_BUDGET_GIB = 107.5          # M5 Max／128 GB 的 Metal 建議上限（實測 OOM 點）

VARIANT_PROFILES = {
    # safe_request_tokens：實測可行的「視窗＋一次生成」最壞情況，也是下面那條
    # 不變式的上限。改預算之前先確認新的組合仍在這個數字之內。
    "flash_next":      {"resident_gib": 96.2, "safe_request_tokens": 8_048},
    "flash_next_reap": {"resident_gib": 68.5, "safe_request_tokens": 20_096},
}

# Shared identity/catalog data. Backend imports remain compatibility aliases.
MODEL_VARIANTS = {
    "original": "qwen_model_path", "mlx_8bit": "qwen_mlx_8bit_path",
    "mlx_6bit": "qwen_mlx_6bit_path", "flash_next": "qwen_flash_next_path",
    "flash_next_reap": "qwen_flash_next_reap_path",
}
VARIANT_DISPLAY = {
    "original": ("Qwen3.8-27B BF16", "約 52 GB"),
    "mlx_8bit": ("Qwen3.8-27B MLX 8-bit", "約 28 GB"),
    "mlx_6bit": ("Qwen3.8-27B MLX 6-bit", "約 21 GB"),
    "flash_next": ("Qwen3.8-Flash-Next MLX 4-bit", "約 98 GB"),
    "flash_next_reap": ("Flash-Next REAP-288 MLX 4-bit", "約 74 GB"),
}
NATIVE_MODEL_CHOICES = {
    "claude": ("opus", "sonnet", "haiku"),
    "codex": ("gpt-5.6-sol", "gpt-5.6-luna", "gpt-5.6-codex", "gpt-5", "gpt-5-codex"),
}

# 任何版本宣告過的預算鍵的聯集。切換版本時要重設的就是這一組，理由見
# variant_settings()。
VARIANT_LIMIT_KEYS = tuple(sorted(
    {key for limits in VARIANT_LIMITS.values() for key in limits}))


# ------------------------------------------------------------------ 思考強度

# 三個後端的合法「思考強度」。這是唯一的來源：後端組指令、TUI 設定浮層、
# 網頁設定 API 都讀這裡，不要再各自寫死清單。
#
#   CLAUDE_EFFORTS  `claude --effort` 認得的值（claude 2.1.251 的 --help）。
#   CODEX_EFFORTS   `-c model_reasoning_effort=` 最後是送進 API 的 reasoning.effort；
#                   送錯值會拿到 400 並附上支援清單，不是靜默忽略。這裡只列
#                   codex 這條路實際會用到的幾檔（`none` 對 agentic 沒有意義）。
#   QWEN_EFFORTS    chat template 寫死的三檔；其他值會讓模板 raise_exception。
#
# 空字串一律排在最前面，代表「不指定」——設定浮層循環一輪之後一定回得到它。
CLAUDE_EFFORTS = ("", "low", "medium", "high", "xhigh", "max")
CODEX_EFFORTS = ("", "minimal", "low", "medium", "high", "xhigh")
QWEN_EFFORTS = ("low", "medium", "xhigh")

# 後端 → (設定 key, 合法值, 預設值)
EFFORT_SETTINGS = {
    "claude": ("claude_effort", CLAUDE_EFFORTS, ""),
    "codex": ("codex_effort", CODEX_EFFORTS, ""),
    "qwen": ("qwen_reasoning_effort", QWEN_EFFORTS, "low"),
}

# 「這個值最後會變成什麼」。介面上一律連同這句一起顯示——只寫 high 的話，
# 使用者無從判斷它是不是真的送出去了，也不知道要去哪裡對照。
EFFORT_DISPATCH = {
    "claude": "claude --effort {value}",
    "codex": '-c model_reasoning_effort="{value}"',
    # 「只在思考開啟時才送」不寫在這裡：思考關著的時候介面會另外標一個 ⚠，
    # 開著的時候那句話只是雜訊。
    "qwen": "chat template reasoning_effort={value}",
}
EFFORT_UNSET = {
    "claude": "不帶 --effort（沿用 claude 自己的預設）",
    "codex": "不帶 -c（沿用 ~/.codex/config.toml 的值）",
}


def effort_dispatch(cfg: dict | None, backend: str) -> str:
    """把某個後端目前的強度講成「實際會送出什麼」。"""
    value = effort_value(cfg, backend)
    if not value:
        return EFFORT_UNSET.get(backend, "不指定")
    return EFFORT_DISPATCH.get(backend, "{value}").format(value=value)


def effort_value(cfg: dict | None, backend: str) -> str:
    """某個後端目前的強度；設定檔被手改成白名單以外的值時回退到預設。

    回退而不是報錯：這個值會被放進 argv，錯字不該變成「把任意字串交給 CLI」，
    也不該讓整個回合失敗——沿用該後端的預設才是最不意外的行為。
    """
    spec = EFFORT_SETTINGS.get(str(backend or "").strip().lower())
    if not spec:
        return ""
    key, allowed, fallback = spec
    value = str((cfg or {}).get(key, fallback) or "").strip().lower()
    return value if value in allowed else fallback


def effort_options(cfg: dict | None) -> dict:
    """放進回合 options 的雲端後端強度。

    auto 路由到最後才知道走哪個後端，所以兩個都帶，由各後端挑自己那個。
    Qwen 的強度走 backend_options["qwen"] 那份設定快照，不在這裡。
    """
    return {key: effort_value(cfg, backend)
            for backend, (key, _, _) in EFFORT_SETTINGS.items()
            if backend != "qwen"}


def variant_limits(variant: str | None) -> dict:
    """回傳某個權重版本**自己宣告**的上下文上限；沒有宣告就回空 dict。

    這是「這個版本說了什麼」，不是「切過去之後設定檔會變成什麼」——後者是
    variant_settings()。要寫進設定檔請用那一個。
    """
    return dict(VARIANT_LIMITS.get(str(variant or "").strip().lower(), {}))


def variant_profile(variant: str | None) -> dict:
    """某個權重版本的記憶體事實；沒有紀錄就回空 dict。"""
    return dict(VARIANT_PROFILES.get(str(variant or "").strip().lower(), {}))


def variant_settings(variant: str | None) -> dict:
    """切到某個權重版本之後，每一個受版本管轄的預算應該是多少。

    **回傳的是完整的聯集，不是該版本宣告的子集**，沒宣告的鍵一律還原成預設值。
    只寫子集是個真的踩過的坑：flash_next 宣告 `qwen_max_tokens: 1024`，
    flash_next_reap 沒有宣告，於是從前者切到後者時那個 1024 原封不動留著——
    設定面板顯示的是 REAP 的預算，實際送出去的卻是完整版的生成上限，而且沒有任何
    地方看得出來。同樣的漏洞在切回 27B 時更嚴重：使用者以為換回大模型了，視窗卻
    還鎖在 6,000。

    代價講清楚：這表示「受版本管轄的鍵」是版本的財產，不是使用者的。使用者在原檔
    版本手動調過的 qwen_max_iterations，繞一趟 flash_next 再回來會變回預設值。用
    可預測換掉靜默不一致——目前選用的版本完全決定這幾個預算，看設定就知道會送什麼。
    """
    limits = variant_limits(variant)
    return {key: limits.get(key, DEFAULTS[key]) for key in VARIANT_LIMIT_KEYS}


def variant_change_notes(variant: str | None) -> list[str]:
    """切換權重版本時要告訴使用者的話。TUI 與網頁共用這一份措辭。

    數字一律由 variant_settings()／VARIANT_PROFILES 算出來，不寫死任何一個版本的
    值——寫死的那一版對另一顆模型每個數字都是錯的。
    """
    settings = variant_settings(variant)
    profile = variant_profile(variant)
    if not variant_limits(variant):
        return ["每一項預算已還原成預設值（這個版本沒有自己的上限）"]

    changed = [f"視窗 {settings['context_window_tokens']:,} tokens",
               f"單輪生成 {settings['qwen_max_tokens']:,}",
               f"末輪生成 {settings['qwen_final_max_tokens']:,}",
               f"輪數上限 {settings['qwen_max_iterations']}"]
    if settings.get("qwen_tools") is False:
        changed.append("工具與可寫 worker 關閉")
    notes = ["已套用這個版本的預算：" + "、".join(changed)]

    resident = profile.get("resident_gib")
    if resident is None:
        return notes
    headroom = round(METAL_BUDGET_GIB - resident, 1)
    reason = (f"原因：這顆載入就佔 {resident} GiB，Metal 上限 "
              f"{METAL_BUDGET_GIB} GiB 只剩約 {headroom} GiB")
    if settings.get("qwen_tools") is False:
        reason += "，連工具 schema 都放不下"
    notes.append(reason + "。放寬任何一項預算都可能 Metal OOM"
                          "——那會拖垮整台機器，不只是這回合失敗")
    return notes


_CONTROL_PLANE_BOOL_KEYS = (
    "qwen_trajectory_journal",
    "qwen_trajectory_enforce",
    "qwen_control_plane_rollback",
    "qwen_status_v2",
    "qwen_capability_escalation",
    "qwen_conflict_protection",
    "qwen_quality_reviewer",
    "qwen_trace_capture_raw",
)


def control_plane_config(raw: dict | None = None) -> dict:
    """Return the validated control-plane slice of a project configuration.

    Project config is deliberately tolerant of unknown/malformed user JSON.  The
    control plane is a trust boundary, so it must not rely on Python truthiness
    (for example ``"false"`` becoming true) or accept unbounded retention values.
    Invalid values fall back to the documented defaults instead of raising.
    """

    source = dict(DEFAULTS)
    if isinstance(raw, dict):
        source.update(raw)
    out: dict = {}
    for key in _CONTROL_PLANE_BOOL_KEYS:
        value = source.get(key)
        out[key] = value if isinstance(value, bool) else DEFAULTS[key]

    def bounded_int(key: str, low: int, high: int) -> int:
        value = source.get(key)
        # bool is an int subclass but is never a meaningful numeric setting.
        if isinstance(value, bool):
            return int(DEFAULTS[key])
        try:
            parsed = int(value)
        except (TypeError, ValueError, OverflowError):
            return int(DEFAULTS[key])
        return max(low, min(high, parsed))

    out["qwen_trace_retention_days"] = bounded_int(
        "qwen_trace_retention_days", 0, 3650)
    out["qwen_trace_max_mb"] = bounded_int("qwen_trace_max_mb", 1, 10240)
    out["qwen_trace_inline_chars"] = bounded_int(
        "qwen_trace_inline_chars", 256, 20000)
    out["qwen_stream_idle_timeout"] = bounded_int(
        "qwen_stream_idle_timeout", 10, 3600)
    out["qwen_trajectory_canary_percent"] = bounded_int(
        "qwen_trajectory_canary_percent", 0, 100)

    mode = source.get("qwen_export_default_mode")
    out["qwen_export_default_mode"] = (
        mode if mode in {"concise", "diagnostic-redacted", "full-local"}
        else DEFAULTS["qwen_export_default_mode"]
    )
    return out


def control_plane_runtime_config(raw: dict | None = None, *,
                                 cohort_key: str = "") -> dict:
    """Resolve shadow/canary/rollback policy for one deterministic turn.

    ``qwen_trajectory_journal`` is never changed here: rollback must preserve
    sidecars for local audit.  Active status/escalation/conflict/reviewer controls
    are disabled together only by the explicit emergency rollback switch.
    """

    import hashlib

    out = control_plane_config(raw)
    key = str(cohort_key or "default-control-plane-cohort")
    bucket = int.from_bytes(
        hashlib.sha256(key.encode("utf-8")).digest()[:8], "big") % 100
    requested = bool(out["qwen_trajectory_enforce"])
    percent = int(out["qwen_trajectory_canary_percent"])
    selected = bool(requested and bucket < percent)
    rollback = bool(out["qwen_control_plane_rollback"])
    out["qwen_trajectory_enforce"] = bool(selected and not rollback)
    if rollback:
        for name in (
                "qwen_status_v2", "qwen_capability_escalation",
                "qwen_conflict_protection", "qwen_quality_reviewer"):
            out[name] = False
    out["rollout"] = {
        "enforcement_requested": requested,
        "canary_percent": percent,
        "cohort_bucket": bucket,
        "canary_selected": selected,
        "rollback": rollback,
        "effective_enforcement": out["qwen_trajectory_enforce"],
        "journal_shadowing": bool(out["qwen_trajectory_journal"]),
    }
    return out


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

    def update_config(self, patch: dict) -> dict:
        """把 patch 併進 config.json 並存檔，回傳併後的完整內容。

        只動指定的 key，其餘原樣保留——使用者手改過的東西不能被覆蓋掉。
        原檔壞掉時視為空物件重建（總比讓設定指令整個失效好）。
        """
        data: dict = {}
        if self.config_file.is_file():
            try:
                loaded = json.loads(self.config_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except (json.JSONDecodeError, OSError, ValueError):
                data = {}
        data.update(patch)
        self.shared_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.config_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
        tmp.replace(self.config_file)      # 原子寫入，中途斷電不會壞檔
        return data

    def save_state(self, state: dict) -> None:
        self.state_file.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
