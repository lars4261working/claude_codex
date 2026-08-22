#!/usr/bin/env bash
# ccb 安裝腳本：
#   1. 把 bin/ccb symlink 到 ~/.local/bin/ccb
#   2. codex 不在 PATH 時，從 VSCode 擴充套件目錄找官方執行檔並 symlink
#   3. 顯示後續步驟
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"

echo "[install] ccb 位置：$REPO_DIR"
mkdir -p "$BIN_DIR"

# --- 1. 安裝 ccb ------------------------------------------------------------
chmod +x "$REPO_DIR/bin/ccb"
ln -sf "$REPO_DIR/bin/ccb" "$BIN_DIR/ccb"
echo "[install] 已連結 $BIN_DIR/ccb"

# --- 2. 讓 codex 可以在終端機直接使用 ---------------------------------------
if command -v codex >/dev/null 2>&1; then
    echo "[install] codex 已在 PATH：$(command -v codex)"
else
    # VSCode 的 Codex 擴充套件自帶 CLI 執行檔，取修改時間最新的版本
    CODEX_BIN="$(ls -t "$HOME"/.vscode/extensions/openai.chatgpt-*/bin/linux-x86_64/codex 2>/dev/null | head -1 || true)"
    if [ -n "$CODEX_BIN" ]; then
        ln -sf "$CODEX_BIN" "$BIN_DIR/codex"
        echo "[install] 已連結 VSCode 擴充套件內的 codex：$CODEX_BIN"
    else
        echo "[install] 警告：找不到 codex 執行檔。若已裝 VSCode Codex 擴充套件，ccb 仍會自動尋找；"
        echo "          或執行：npm install -g @openai/codex"
    fi
fi

# --- 3. PATH 檢查與後續步驟 --------------------------------------------------
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "[install] 注意：$BIN_DIR 不在 PATH，請在 ~/.bashrc 加入：export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
esac

echo
echo "安裝完成。後續步驟："
echo "  cd 你的專案目錄"
echo "  ccb init          # 初始化（建立 .ai-shared/、注入 CLAUDE.md / AGENTS.md）"
echo "  ccb hook          # （建議）Claude 每輪對話後自動同步"
echo "  ccb claude        # 或 ccb codex，開始工作"
echo "詳細說明見 README.md 與 docs/USAGE.md"
