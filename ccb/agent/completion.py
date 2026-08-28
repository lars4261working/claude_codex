"""Qwen agent 的任務完成契約與可驗證效果。

這一層刻意只做保守、確定性的判斷：從使用者明確要求推導必要效果，
再從工具層留下的結構化事件查證。它不請模型自評，也不解析 UI 顯示文字。
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterable


class TaskPhase(str, Enum):
    UNDERSTAND = "understand"
    PLAN = "plan"
    ACT = "act"
    VERIFY = "verify"
    FINAL = "final"


@dataclass(frozen=True)
class ToolEvent:
    """一次工具嘗試的結構化證據；sequence 是回合內的嚴格時間序。"""

    sequence: int
    tool: str
    ok: bool
    path: str | None = None
    command: str | None = None
    returncode: int | None = None
    timed_out: bool = False
    artifact: str | None = None
    # None 保留給舊事件／非寫入工具；False 代表工具成功回傳但內容其實沒變。
    changed: bool | None = None
    test_framework: str | None = None
    tests_passed: int | None = None
    tests_failed: int | None = None
    tests_skipped: int | None = None
    source_id: str | None = None
    url: str | None = None
    content_type: str | None = None
    byte_count: int | None = None
    sha256: str | None = None


@dataclass(frozen=True)
class CompletionContract:
    require_mutation: bool = False
    require_tests: bool = False
    require_image: bool = False
    require_web_source: bool = False
    require_download: bool = False
    tests_opted_out: bool = False

    @property
    def required_effects(self) -> tuple[str, ...]:
        effects = []
        if self.require_mutation:
            effects.append("mutation")
        if self.require_tests:
            effects.append("tests")
        if self.require_image:
            effects.append("image")
        if self.require_web_source:
            effects.append("web_source")
        if self.require_download:
            effects.append("download")
        return tuple(effects)

    @property
    def is_action(self) -> bool:
        return bool(self.required_effects)


# Only tools that mutate the parent-visible workspace belong here.  Worker edit
# and test events live in a nested context and must never be copied into the
# parent journal; collecting a worker bundle is deliberately not a mutation.
MUTATION_TOOLS = frozenset({
    "write_file", "edit_file", "edit_document", "apply_patch",
    "merge_worker_patches",
})


_ACTION_PREFIX = r"(?:請|幫我|麻煩|直接|現在|開始|著手|替我|協助我|把|將)"
_MUTATION_VERB = (
    r"(?:修復|修正|修好|改好|修改|改掉|更新|實作|實現|新增|建立|創建|"
    r"寫入|寫出|重構|刪除|移除|加入|套用|安裝|升級|補上)"
)
_CODE_OBJECT = (
    r"(?:程式|代碼|原始碼|檔案|設定|功能|bug|問題|測試|專案|repo|模組|"
    r"函式|類別|介面|工具|文件|頁面|網站|agent|tui|html|readme|"
    r"\.py\b|\.js\b|\.ts\b|\.md\b|\.html?\b)"
)
# 「需要寫檔」與「需要跑測試」是兩件事。獨立的 README、介紹 .md 或
# 靜態 HTML 也需要 mutation 證據，但沒有可執行測試可以驗證內容。只對明確
# 程式語境自動加上測試義務；使用者明說「跑測試」時仍不受此限制。
_IMPLICIT_TEST_CONTEXT = re.compile(
    r"(?:程式|代碼|原始碼|bug|測試|功能|專案|repo|模組|"
    r"函式|類別|介面|工具|agent|tui|api|後端|前端|"
    r"\.py\b|\.js\b|\.jsx\b|\.ts\b|\.tsx\b|\.go\b|\.rs\b|"
    r"\.swift\b|\.java\b|\.kt\b|\.rb\b|\.php\b|\.c(?:pp)?\b)",
    re.IGNORECASE,
)
_IMAGE_OBJECT = r"(?:圖|圖片|照片|海報|插圖|圖示|logo|icon|png|jpe?g|webp)"
_IMAGE_VERB = r"(?:畫|生成|生出|製作|改圖|修圖|編輯|重繪|換成|改成)"

_READ_ONLY = re.compile(
    r"(?:只|僅)(?:要|需|需要)?(?:分析|說明|解釋|診斷|審查|review|報告)|"
    r"(?:不要|不可|無需|不必)(?:修改|改動|寫入|實作|執行)|"
    r"(?:為什麼|原因是什麼|如何|怎麼)(?:做|修|改|處理)",
    re.IGNORECASE,
)

_TEST_OPT_OUT = re.compile(
    r"(?:不要|不用|不必|無需|跳過).{0,8}(?:跑|執行|運行)?(?:任何|全部|所有)?測試|"
    r"(?:do\s+not|don't|dont)\s+(?:run\s+)?tests?|skip\s+(?:the\s+)?tests?",
    re.IGNORECASE,
)

_WEB_SOURCE_REQUEST = re.compile(
    r"(?:搜尋|查詢|查一下|找一下|上網|瀏覽).{0,12}(?:網路|網頁|網站|官網|官方|"
    r"最新|目前|現在|來源)|(?:最新|目前|今天|現任|即時).{0,18}(?:資訊|消息|版本|"
    r"價格|規則|文件|狀態|新聞)|(?:附上|提供|列出|引用).{0,10}(?:來源|連結|出處)|"
    r"(?:search|browse|look\s+up).{0,12}(?:web|online|official|latest|"
    r"current)|(?:latest|current|today(?:'s)?).{0,16}(?:version|docs?|"
    r"information|news|price|status)",
    re.IGNORECASE,
)

_ENGLISH_SEARCH_REQUEST = re.compile(
    r"(?:^|[.!?;\n]\s*|\b(?:please|kindly)\s+|"
    r"\b(?:can|could|would|will)\s+you\s+(?:please\s+)?|"
    r"\bi\s+(?:need|want)\s+you\s+to\s+)"
    r"(?:search|browse|look\s+up)\b", re.IGNORECASE)
_CHINESE_SEARCH_REQUEST = re.compile(
    r"(?:^|[。！？；\n]\s*)"
    r"(?:(?:請(?:幫我)?|幫我|麻煩(?:幫我)?|替我)\s*)?"
    r"(?:搜尋|查詢|查一下|找一下)", re.IGNORECASE)
_ENGLISH_SOURCE_REQUEST = re.compile(
    r"\b(?:cite|provide|list|find|show(?:\s+me)?|give(?:\s+me)?)\b"
    r"[^.!?\n]{0,28}"
    r"\b(?:sources?|links?|references?)\b"
    r"(?!\.[A-Za-z0-9])(?!\s+(?:files?|code|paths?|directories|folders)\b)|"
    r"\b(?:i|we)\s+(?:need|want)\b[^.!?\n]{0,24}"
    r"\b(?:sources?|links?|references?)\b"
    r"(?!\.[A-Za-z0-9])(?!\s+(?:files?|code|paths?|directories|folders)\b)|"
    r"\b(?:what|which)(?:\s+are)?(?:\s+the)?\s+"
    r"(?:sources?|links?|references?)\b"
    r"(?!\.[A-Za-z0-9])(?!\s+(?:files?|code|paths?|directories|folders)\b)|"
    r"\bwhere\s+(?:are\s+(?:the\s+)?|can\s+(?:i|we)\s+find\s+)"
    r"(?:sources?|links?|references?)\b"
    r"(?!\.[A-Za-z0-9])(?!\s+(?:files?|code|paths?|directories|folders)\b)|"
    r"\b(?:sources?|links?|references?)\b"
    r"(?!\.[A-Za-z0-9])(?!\s+(?:files?|code|paths?|directories|folders)\b)"
    r"(?:\s+for\b|[^.!?\n]{0,24}"
    r"\b(?:cite|provide|list|find|show|give)\b)", re.IGNORECASE)
_CHINESE_SOURCE_REQUEST = re.compile(
    r"(?:請\s*)?(?:附(?:上)?|給我|提供|列出|引用).{0,16}"
    r"(?:資料來源|來源|參考連結|參考資料|連結|出處)|"
    r"(?:有哪些|哪些|是什麼).{0,12}"
    r"(?:資料來源|來源|參考連結|參考資料|出處)|"
    r"(?:資料來源|來源|參考連結|參考資料|出處).{0,12}"
    r"(?:有哪些|哪些|是什麼|在哪(?:裡|里)?)|"
    r"(?:資料來源|(?:這個)?說法.{0,4}來源|來源)(?=\s*[？?]|\s*$)",
    re.IGNORECASE)
_STRONG_WEB_CUE = re.compile(
    r"(?:網路|網頁|網站|官網|官方|上網|網際網路)|"
    r"\b(?:web|online|internet|latest|current|official|github|gitlab|"
    r"pypi|npm|stackoverflow)\b", re.IGNORECASE)
_LOCAL_SEARCH_TARGET = re.compile(
    r"\b(?:workspace|project|repository|repo|codebase|directory|folder|"
    r"files?|paths?|config|configuration|settings?)\b|"
    r"\b[\w.-]+\.(?:py|js|ts|go|rs|swift|md|json|ya?ml|toml|sh|html?|css|"
    r"rb|php|java|kt|c|cpp|h|cs|sql)\b|"
    r"\b(?:readme|license|makefile|dockerfile)\b|"
    r"(?:工作區|專案|儲存庫|程式碼|目錄|資料夾|檔案|路徑|設定|功能)",
    re.IGNORECASE)

_HTTPS_URL_REQUEST = re.compile(r"https://\S+", re.IGNORECASE)
_WEB_PAGE_READ_REQUEST = re.compile(
    r"(?:讀取|閱讀|查看|看看|開啟|打開|摘要|整理|說明).{0,24}https://|"
    r"https://\S+.{0,24}(?:摘要|內容|說明)|"
    r"https://\S+.{0,48}\b(?:summari[sz]e|explain|inspect|read)\b|"
    r"(?:read|open|inspect|summari[sz]e|explain).{0,24}https://",
    re.IGNORECASE)

_DOWNLOAD_REQUEST = re.compile(
    r"(?:下載|抓下來|存下來|儲存|保存|另存).{0,24}(?:檔案|資料|頁面|https?://|到|為)|"
    r"(?:download|save).{0,20}(?:file|dataset|page|https?://|\bto\b)",
    re.IGNORECASE,
)


def infer_contract(text: str, tool_names: Iterable[str], *,
                   has_images: bool = False) -> CompletionContract:
    """從最新使用者訊息推導保守的必要效果。

    只有對應工具真的可用才建立義務；權限不足時由既有誠實回覆規則處理，
    不讓 harness 強迫模型做一件本回合架構上不可能的事。
    """
    body = str(text or "").strip()
    names = set(tool_names)
    if not body:
        return CompletionContract()

    # 「不要只說明」其實是在加強行動要求，不能被下面的「只說明」排除。
    guard = re.sub(r"(?:不要|不可)只(?:做)?(?:說明|分析|解釋)", "", body,
                   flags=re.IGNORECASE)
    # 「請修正，但不要跑測試」仍是 mutation；先拿掉 opt-out，避免 _READ_ONLY
    # 裡的「不要執行」把整個動作任務誤判成唯讀。
    tests_opted_out = bool(_TEST_OPT_OUT.search(body))
    guard = _TEST_OPT_OUT.sub("", guard)
    read_only = bool(_READ_ONLY.search(guard))

    image_requested = bool(
        re.search(_ACTION_PREFIX + r".{0,16}" + _IMAGE_VERB + r".{0,16}" + _IMAGE_OBJECT,
                  body, re.IGNORECASE)
        or re.search(_ACTION_PREFIX + r".{0,16}" + _IMAGE_OBJECT + r".{0,24}" + _IMAGE_VERB,
                     body, re.IGNORECASE)
        or re.search(r"(?:^|[。；;\n])\s*" + _IMAGE_VERB + r".{0,16}" + _IMAGE_OBJECT,
                     body, re.IGNORECASE)
        or re.search(r"(?:please\s+)?(?:generate|draw|edit|retouch)\s+.{0,20}"
                     r"(?:image|photo|poster|logo|icon)", body, re.IGNORECASE)
        or (has_images and re.search(
            r"(?:把|將|請|幫我).{0,40}(?:改成|換成|修改|編輯|重繪|移除|加上)",
            body, re.IGNORECASE))
    )

    explicit_mutation = bool(
        re.search(_ACTION_PREFIX + r".{0,80}" + _MUTATION_VERB,
                  body, re.IGNORECASE)
        or re.search(r"(?:^|[。；;\n])\s*" + _MUTATION_VERB,
                     body, re.IGNORECASE)
        or re.search(r"(?:please\s+|^)(?:fix|modify|update|implement|refactor|"
                     r"create|write|add|remove)\b", body, re.IGNORECASE)
    )
    code_context = bool(re.search(_CODE_OBJECT, body, re.IGNORECASE))
    mutation_requested = explicit_mutation and code_context and not read_only

    tests_requested = bool(
        re.search(r"(?:執行|跑|重跑|運行|通過|確認).{0,16}(?:所有)?測試", body)
        or re.search(r"(?:所有|全部).{0,6}測試", body)
        or re.search(r"(?:寫|新增|補).{0,8}測試", body)
        or re.search(r"(?:run|execute|rerun|pass)\s+(?:the\s+|all\s+)?"
                     r"(?:tests?|test\s+suite)\b", body, re.IGNORECASE)
        or re.search(r"make\s+(?:all\s+)?tests?\s+pass", body, re.IGNORECASE)
    ) and not read_only

    download_requested = bool(_DOWNLOAD_REQUEST.search(body))
    english_search = bool(_ENGLISH_SEARCH_REQUEST.search(body))
    chinese_search = bool(_CHINESE_SEARCH_REQUEST.search(body))
    english_source = bool(_ENGLISH_SOURCE_REQUEST.search(body))
    chinese_source = bool(_CHINESE_SOURCE_REQUEST.search(body))
    strong_web = bool(_STRONG_WEB_CUE.search(body)
                      or _HTTPS_URL_REQUEST.search(body))
    local_target = bool(_LOCAL_SEARCH_TARGET.search(body))
    english_web = english_search and (
        not local_target or strong_web or english_source)
    chinese_web = chinese_search and (not local_target or strong_web)
    english_source_web = english_source and (not local_target or strong_web)
    chinese_source_web = chinese_source and (not local_target or strong_web)
    base_research = bool(_WEB_SOURCE_REQUEST.search(body))
    guarded_research = base_research and (not local_target or strong_web)
    web_requested = bool(
        guarded_research
        or english_web
        or chinese_web
        or english_source_web
        or chinese_source_web
        or _WEB_PAGE_READ_REQUEST.search(body)
        or (_HTTPS_URL_REQUEST.search(body) and not download_requested)
    )

    # 圖片編輯是獨立效果，不把它誤算成程式檔案 mutation。
    require_image = image_requested and "generate_image" in names and not read_only
    require_mutation = mutation_requested and bool(MUTATION_TOOLS & names)
    can_test = bool({"run_bash", "run_tests"} & names)
    # 原生 run_tests 可用時，修改程式本身就帶驗證義務；使用者可明確 opt out。
    require_tests = (tests_requested or
                     (mutation_requested and "run_tests" in names
                      and bool(_IMPLICIT_TEST_CONTEXT.search(body)))) \
        and can_test and not tests_opted_out
    require_web_source = web_requested and "read_webpage" in names
    require_download = download_requested and "download_file" in names
    return CompletionContract(require_mutation, require_tests, require_image,
                              require_web_source, require_download,
                              tests_opted_out=bool(mutation_requested
                                                   and tests_opted_out))


def is_test_command(command: str) -> bool:
    """辨識退出碼可靠的測試 runner，不把 echo 或被遮蔽的失敗當證據。"""
    try:
        lexer = shlex.shlex(str(command or ""), posix=True,
                           punctuation_chars=";&|")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:  # 未閉合引號等壞掉的 shell 語法不可能成為可靠測試證據
        return False

    segments: list[list[str]] = []
    operators: list[str] = []
    current: list[str] = []
    for token in tokens:
        if token and all(char in ";&|" for char in token):
            operators.append(token)
            if current:
                segments.append(current)
                current = []
        else:
            current.append(token)
    if current:
        segments.append(current)
    # pipe 與 `||` 的整體退出碼不可靠；`pytest || true` 是最典型的假成功。
    # `cd app && pytest` 則安全，因為最後退出碼仍是最後那個測試 runner。
    if any("|" in operator or operator == "&" for operator in operators):
        return False
    return bool(segments and _is_test_segment(segments[-1]))


_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)?)?$", re.IGNORECASE)
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.DOTALL)


def _is_test_segment(raw_tokens: list[str]) -> bool:
    tokens = list(raw_tokens)
    while tokens and _ASSIGNMENT.fullmatch(tokens[0]):
        tokens.pop(0)
    if tokens and _basename(tokens[0]) == "env":
        tokens.pop(0)
        while tokens and (tokens[0].startswith("-")
                          or _ASSIGNMENT.fullmatch(tokens[0])):
            tokens.pop(0)
    if not tokens:
        return False

    head = _basename(tokens[0])
    rest = tokens[1:]
    if head in {"pytest", "py.test", "tox", "nox", "nosetests", "ctest",
                "phpunit", "rspec"}:
        return True
    if _PYTHON.fullmatch(head):
        if len(rest) >= 2 and rest[0] == "-m" and rest[1] in {"pytest", "unittest"}:
            return True
        script = next((token for token in rest if not token.startswith("-")), "")
        return bool(script.lower().endswith(".py")
                    and "test" in _basename(script))
    if head == "uv" and len(rest) >= 2 and rest[0] == "run":
        return _is_test_segment(rest[1:])
    if head in {"npm", "pnpm", "yarn", "bun", "composer"}:
        return bool(rest and (rest[0] == "test"
                              or len(rest) >= 2 and rest[:2] == ["run", "test"]))
    if head in {"cargo", "go", "swift", "dotnet", "mix", "deno"}:
        return bool(rest and rest[0] == "test")
    if head in {"gradle", "gradlew", "mvn", "make", "rake"}:
        return any(token.lower() == "test" or token.lower().endswith(":test")
                   for token in rest)
    if head == "xcodebuild":
        return any(token.lower() == "test" for token in rest)
    if head == "bundle" and len(rest) >= 2 and rest[:2] == ["exec", "rspec"]:
        return True
    return False


def _basename(value: str) -> str:
    return str(value).replace("\\", "/").rsplit("/", 1)[-1].lower()


def satisfied_effects(contract: CompletionContract,
                      events: Iterable[ToolEvent]) -> set[str]:
    items = list(events)
    satisfied: set[str] = set()
    mutation_events = [e for e in items
                       if e.ok and e.tool in MUTATION_TOOLS
                       and e.changed is not False]
    image_events = [e for e in items if e.ok and e.tool == "generate_image"
                    and e.artifact and _artifact_exists(e.artifact)]
    source_events = [e for e in items if e.ok and e.tool == "read_webpage"
                     and e.source_id and e.url]
    download_events = [e for e in items if e.ok and e.tool == "download_file"
                       and e.artifact and _artifact_exists(e.artifact)]
    if mutation_events:
        satisfied.add("mutation")
    if image_events:
        satisfied.add("image")
    if source_events:
        satisfied.add("web_source")
    if download_events:
        satisfied.add("download")

    last_change = max((e.sequence for e in mutation_events + image_events), default=0)
    if any(e.tool in ("run_bash", "run_tests")
           and (e.tool == "run_tests" or is_test_command(e.command or ""))
           and not e.timed_out and e.returncode == 0 and e.sequence > last_change
           for e in items):
        satisfied.add("tests")
    return satisfied & set(contract.required_effects)


def missing_effects(contract: CompletionContract,
                    events: Iterable[ToolEvent]) -> tuple[str, ...]:
    satisfied = satisfied_effects(contract, events)
    return tuple(effect for effect in contract.required_effects
                 if effect not in satisfied)


def derive_phase(contract: CompletionContract,
                 events: Iterable[ToolEvent]) -> TaskPhase:
    items = list(events)
    missing = set(missing_effects(contract, items))
    if not contract.is_action or not missing:
        return TaskPhase.FINAL
    successful = [event for event in items if event.ok]
    if not successful:
        return TaskPhase.UNDERSTAND
    if {"mutation", "image", "web_source", "download"} & missing:
        if successful[-1].tool == "todo":
            return TaskPhase.PLAN
        return TaskPhase.ACT
    return TaskPhase.VERIFY


def missing_labels(effects: Iterable[str]) -> list[str]:
    labels = {
        "mutation": "尚未成功修改檔案",
        "tests": "尚未在最後修改後跑出退出碼 0 的測試",
        "image": "尚未產生存在於磁碟的圖片輸出",
        "web_source": "尚未成功讀取可引用的網頁來源",
        "download": "尚未下載並保存存在於工作區的檔案",
    }
    return [labels.get(effect, effect) for effect in effects]


def build_metrics(contract: CompletionContract, events: Iterable[ToolEvent], *,
                  elapsed_seconds: float, model_rounds: int, tool_calls: int,
                  input_tokens: int, output_tokens: int,
                  false_success_detected: bool,
                  outcome_ok: bool = True,
                  tool_pack: str = "",
                  repair_attempts: int = 0,
                  resumed: bool = False) -> dict:
    items = list(events)
    satisfied = satisfied_effects(contract, items)
    missing = [e for e in contract.required_effects if e not in satisfied]
    return {
        "task_completed": bool(outcome_ok and not missing),
        "required_effects": list(contract.required_effects),
        "satisfied_effects": [e for e in contract.required_effects if e in satisfied],
        "missing_effects": missing,
        "false_success_detected": bool(false_success_detected),
        "elapsed_seconds": round(max(0.0, elapsed_seconds), 3),
        "model_rounds": int(model_rounds),
        "tool_calls": int(tool_calls),
        "input_tokens": int(input_tokens),
        "output_tokens": int(output_tokens),
        "tool_pack": str(tool_pack or ""),
        "tests_opted_out": bool(contract.tests_opted_out),
        "repair_attempts": max(0, int(repair_attempts)),
        "resumed": bool(resumed),
        "web_sources_read": len({e.source_id for e in items
                                  if e.ok and e.tool == "read_webpage"
                                  and e.source_id}),
        "downloads_persisted": len({e.artifact for e in items
                                     if e.ok and e.tool == "download_file"
                                     and e.artifact and _artifact_exists(e.artifact)}),
        "image_edit_target_hit": None,
        "image_preservation": None,
    }


def _artifact_exists(value: str) -> bool:
    try:
        return Path(value).expanduser().is_file()
    except (OSError, ValueError):
        return False


_MARKDOWN_HTTPS_LINK = re.compile(
    r"\[([^\]\n]+)\]\((https://[^\s<>\"'()]+)\)", re.IGNORECASE)
_BARE_HTTPS_URL = re.compile(r"https://[^\s<>\"'()]+", re.IGNORECASE)


def _transform_outside_code(text: str, transform) -> str:
    """Transform prose while preserving fenced and inline code byte-for-byte."""
    fenced = str(text).split("```")
    for fence_index in range(0, len(fenced), 2):
        inline = re.split(r"(`[^`\n]*`)", fenced[fence_index])
        for inline_index in range(0, len(inline), 2):
            inline[inline_index] = transform(inline[inline_index])
        fenced[fence_index] = "".join(inline)
    return "```".join(fenced)


def _prose_only(text: str) -> str:
    fenced = str(text).split("```")
    return "".join(re.sub(r"`[^`\n]*`", "", fenced[index])
                   for index in range(0, len(fenced), 2))


def append_source_footer(text: str, sources: Iterable[dict]) -> str:
    """Keep only registered HTTPS citations and append any missing sources."""
    registered: list[tuple[str, str, str]] = []
    allowed_urls: set[str] = set()
    for index, item in enumerate(sources, start=1):
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url.startswith("https://") or url in allowed_urls:
            continue
        allowed_urls.add(url)
        source_id = str(item.get("source_id") or f"S{index}").strip()[:20]
        title = re.sub(r"[\[\]\r\n]+", " ",
                       str(item.get("title") or url)).strip()[:200]
        registered.append((source_id or f"S{index}", title or url, url))

    body = str(text or "").rstrip()

    # The model can see search candidates and can also hallucinate URLs.  Once a
    # source registry exists, neither may be rendered with the same citation
    # affordance as an actually-read page.
    def sanitize_markdown(match: re.Match) -> str:
        if match.group(2) in allowed_urls:
            return match.group(0)
        return f"{match.group(1)}（未讀來源連結已移除）"

    def sanitize_prose(prose: str) -> str:
        prose = _MARKDOWN_HTTPS_LINK.sub(sanitize_markdown, prose)
        return _BARE_HTTPS_URL.sub(
            lambda match: (match.group(0) if match.group(0) in allowed_urls
                           else "（未讀來源連結已移除）"),
            prose,
        )

    body = _transform_outside_code(body, sanitize_prose)
    cited_prose = _prose_only(body)

    missing: list[tuple[str, str, str]] = []
    for source_id, title, url in registered:
        if url in cited_prose:
            continue
        missing.append((source_id, title, url))
    if not missing:
        return body
    footer = "\n".join(f"- [{source_id} {title}]({url})"
                       for source_id, title, url in missing)
    return body + ("\n\n" if body else "") + "來源：\n" + footer
