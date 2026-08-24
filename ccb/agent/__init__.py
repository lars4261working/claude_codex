"""ccb 的本機代理層：讓本機 Qwen3 具備工具、上下文與 harness。

    sandbox.py   工作區邊界、權限等級、危險指令攔截
    limits.py    所有輸出上限與截斷（單一定義處）
    tools.py     靜態工具 registry、動態工具包與實作
    prompt.py    系統提示詞、專案記憶、代理狀態列
    client.py    mlx_lm server 串流客戶端 + tool_call 解析
    loop.py      agentic 迴圈（約束 / 驗證 / 糾正 / 收斂）

外部只需要用到 `build_agent` 與 `AgentSession`；其餘皆為實作細節。
"""

from .sandbox import ToolError, Workspace           # noqa: F401
from .loop import LoopConfig, LoopResult, run_agent_loop   # noqa: F401
from .client import ClientError, MlxClient          # noqa: F401
from .tools import TOOLS, available_tools, openai_schema   # noqa: F401

__all__ = [
    "ToolError", "Workspace", "LoopConfig", "LoopResult", "run_agent_loop",
    "ClientError", "MlxClient", "TOOLS", "available_tools", "openai_schema",
]
