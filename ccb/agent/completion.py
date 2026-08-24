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


@dataclass(frozen=True)
class CompletionContract:
    require_mutation: bool = False
    require_tests: bool = False
    require_image: bool = False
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
        return tuple(effects)

    @property
    def is_action(self) -> bool:
        return bool(self.required_effects)


_ACTION_PREFIX = r"(?:請|幫我|麻煩|直接|現在|開始|著手|替我|協助我|把|將)"
_MUTATION_VERB = (
    r"(?:修復|修正|修好|改好|修改|改掉|更新|實作|實現|新增|建立|創建|"
    r"寫入|寫出|重構|刪除|移除|加入|套用|安裝|升級|補上)"
)
_CODE_OBJECT = (
    r"(?:程式|代碼|原始碼|檔案|設定|功能|bug|問題|測試|專案|repo|模組|"
    r"函式|類別|介面|工具|agent|tui|\.py\b|\.js\b|\.ts\b|\.md\b)"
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

    # 圖片編輯是獨立效果，不把它誤算成程式檔案 mutation。
    require_image = image_requested and "generate_image" in names and not read_only
    require_mutation = mutation_requested and bool(
        {"write_file", "edit_file", "apply_patch"} & names)
    can_test = bool({"run_bash", "run_tests"} & names)
    # 原生 run_tests 可用時，修改程式本身就帶驗證義務；使用者可明確 opt out。
    require_tests = (tests_requested or
                     (mutation_requested and "run_tests" in names)) \
        and can_test and not tests_opted_out
    return CompletionContract(require_mutation, require_tests, require_image,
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
                       if e.ok and e.tool in ("write_file", "edit_file",
                                              "apply_patch")
                       and e.changed is not False]
    image_events = [e for e in items if e.ok and e.tool == "generate_image"
                    and e.artifact and _artifact_exists(e.artifact)]
    if mutation_events:
        satisfied.add("mutation")
    if image_events:
        satisfied.add("image")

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
    if "mutation" in missing or "image" in missing:
        if successful[-1].tool == "todo":
            return TaskPhase.PLAN
        return TaskPhase.ACT
    return TaskPhase.VERIFY


def missing_labels(effects: Iterable[str]) -> list[str]:
    labels = {
        "mutation": "尚未成功修改檔案",
        "tests": "尚未在最後修改後跑出退出碼 0 的測試",
        "image": "尚未產生存在於磁碟的圖片輸出",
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
        "image_edit_target_hit": None,
        "image_preservation": None,
    }


def _artifact_exists(value: str) -> bool:
    try:
        return Path(value).expanduser().is_file()
    except (OSError, ValueError):
        return False
