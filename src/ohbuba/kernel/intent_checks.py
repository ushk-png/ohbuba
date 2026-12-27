"""4단계 보완: 추측 보이기, 산출물 대조, 질문 규칙, 유형 어긋남 기록, 읽기 유형의 쓰기 확인.

kernel/loop.py에는 부르는 줄만 둔다. 어느 것도 승인 카드를 만들거나 모델을 따로 부르지 않는다.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any

from ohbuba.kernel import intent, intent_hooks, prohibit, prohibit_hooks
from ohbuba.kernel.work_contract import NOTICE_HEAD, extract_deliverables
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.readonly_shell import classify_shell_command
from ohbuba.safety.secrets import redact

ASK_PROMPT = """질문과 되읽기 규칙:
- 추측이 결과를 크게 바꾸고 되돌리기 어려울 때만 묻습니다. 그 밖에는 되돌릴 수 있는 쪽으로 정하고 진행합니다. 요청이 "모호한가"는 묻지 않습니다.
- 질문은 한 번에 최대 3개를 모아 묻고, 질문마다 권하는 기본값(되돌릴 수 있는 쪽)을 붙입니다. 답이 없으면 그 항목은 하지 않고 보류합니다.
- 인증, 설정, DB처럼 핵심인 곳을 바꾸는데 추측한 것이 있으면 고치기 전에 묻습니다. 사용자가 직접 시킨 내용은 다시 묻지 않습니다.
- 이해한 내용을 되읽어 확인받는 것은 승인 카드도 휴지통도 없는, 되돌리기 어려운 일에만 합니다."""

READ_TYPES = frozenset(intent.TYPES.index(t) for t in ("조사·비교", "판단·검토", "원인 찾기", "글 가공"))
_FILE_TOOLS = frozenset({"files_edit", "files_delete", "files_move"})

CHECK_WRITE = ("아직 실행하지 않았습니다. 지금 항목의 유형({types})은 읽기만 하는 일인데 파일을 바꾸려 합니다. 요청이 고치기까지 "
               "포함하는지 확인하고, 맞으면 intent_set으로 유형을 고친 뒤 같은 호출을 다시 보내세요. 아니면 바꾸지 말고 결과를 답하세요."
               "(이 안내는 한 번만 합니다.)")


@dataclass
class State:
    """실행(run) 하나의 값."""

    deliverables_checked: bool = False
    write_checked: bool = False
    tools: int = 0  # 실행한 도구 호출 수
    changed_existing: bool = False  # 있던 파일을 바꾸거나 지우거나 옮겼다
    created: bool = False  # 새 파일이 생겼다
    commands: bool = False  # 읽기 전용이 아닌 명령이나 밖으로 나가는 도구를 돌렸다
    ran: bool = False  # 셸이나 파일 이동이 있었다
    pending: tuple[bool, bool] = (False, False)  # 이번 호출이 (있던 파일을 바꾸는가, 새 파일을 만드는가)


def _setting(kernel: Any, name: str, default: bool) -> bool:
    return bool((kernel._config.raw.get(name) or {}).get("enabled", default))


def ask_rules(kernel: Any) -> bool:
    """질문 규칙을 켠 대화인가. 대화의 첫 확인 때 정하고 새 대화까지 바꾸지 않는다(앞부분 고정)."""
    ctx = kernel._active_context()
    if ctx.ask_rules_on is None:
        ctx.ask_rules_on = _setting(kernel, "ask_rules", False)
    return ctx.ask_rules_on


def new_conversation(kernel: Any) -> None:
    kernel._active_context().ask_rules_on = None


def prompt_parts(kernel: Any) -> list[str]:
    return [ASK_PROMPT] if ask_rules(kernel) else []


# ------------------------------------------------------------------ 산출물 대조
def missing_deliverables(request: str, texts: list[str]) -> list[str]:
    """코드가 요청에서 뽑은 산출물 가운데 항목의 목표·완료 조건 어디에도 없는 것."""
    body = "".join(texts).casefold().replace(" ", "")
    missing = []
    for item in extract_deliverables(request):
        label = re.sub(r"^제출물:\s*|\s*(?:최소\s*)?\d+\s*개(?:\s*이상)?$", "", item).strip()
        words = label.split()
        if words and words[-1].casefold() not in body:
            missing.append(item)
    return missing


def take_notices(kernel: Any, run: Any) -> list[str]:
    """이해 기록이 생긴 뒤 다음 모델 호출 앞에서 한 번만 대조한다."""
    state = run.checks
    if state.deliverables_checked or not run.intent.recorded or not intent_hooks.enabled(kernel):
        return []
    state.deliverables_checked = True
    session = kernel._session
    request = " ".join([str(session.turn_message or ""), *map(str, session.midrun_texts)])
    texts = [f"{i.goal} {i.done_when}" for i in intent_hooks.items(kernel).active()]
    missing = missing_deliverables(request, texts)
    if not missing:
        return []
    return [f"{NOTICE_HEAD} 요청의 산출물 가운데 항목 목록에 없는 것: {'; '.join(missing)}. 빠졌으면 intent_set으로 항목이나 "
            "완료 조건에 넣고 함께 만드세요. 이미 포함된 것이면 그대로 진행하세요."]


# ------------------------------------------------------------------ 쓰기
def _temporary(path: str) -> bool:
    return "/.ohbuba/repro/" in f"/{path.replace(os.sep, '/')}"


def _changes(kernel: Any, name: str, args: dict[str, Any], tool: Any) -> tuple[bool, bool]:
    """(있던 파일을 바꾸거나 없애는가, 새 파일을 만드는가). 임시 재현 파일은 뺀다."""
    if name not in _FILE_TOOLS and name != "shell_run":
        return False, False
    changed = created = False
    for touch in prohibit_hooks.touches(kernel, name, args, tool):
        if touch.path is None or _temporary(touch.path):
            continue
        if touch.op == prohibit.CREATE:
            created = True
        elif name != "files_move" or touch.op == prohibit.DELETE:  # 이동의 새 자리는 원래 자리로 이미 센다
            changed = changed or os.path.exists(touch.path)
    return changed, created


def _read_only_types(kernel: Any) -> list[str]:
    """지금 항목이 모두 읽기만 하는 유형이면 그 이름들, 아니면 빈 목록."""
    if not intent_hooks.enabled(kernel):
        return []
    types = {i.shown_type for i in intent_hooks.items(kernel).active()}
    return [intent.TYPES[t] for t in sorted(types)] if types and types <= READ_TYPES else []


def concerns(kernel: Any, run: Any, name: str, raw_args: str) -> bool:
    """묶음 승인 카드에서 빼야 할 호출인가(먼저 되돌릴 호출)."""
    if run.checks.write_checked or not _setting(kernel, "read_write_check", True) or not _read_only_types(kernel):
        return False
    try:
        prepared = kernel._tools.prepare(name, raw_args)
    except Exception:  # noqa: BLE001 - 인자가 틀린 호출은 어차피 실행되지 않는다
        return False
    return _changes(kernel, name, prepared.args, prepared.tool)[0]


def before_tool(kernel: Any, run: Any, name: str, args: dict[str, Any], tool: Any) -> str | None:
    """읽기 유형에서 있던 파일을 처음 바꾸려 하면 실행하지 않고 돌려줄 글. 그 밖에는 None."""
    state = run.checks
    state.pending = _changes(kernel, name, args, tool)
    if state.write_checked or not state.pending[0] or not _setting(kernel, "read_write_check", True):
        return None
    types = _read_only_types(kernel)
    if not types:
        return None
    state.write_checked = True
    return CHECK_WRITE.format(types=", ".join(types))


def after_tool(kernel: Any, run: Any, name: str, args: dict[str, Any], tool: Any, *, ok: bool) -> None:
    state = run.checks
    state.tools += 1
    state.ran = state.ran or name in ("shell_run", "files_move")
    if ok:
        state.changed_existing = state.changed_existing or state.pending[0]
        state.created = state.created or state.pending[1]
    if name == "shell_run":
        state.commands = state.commands or not classify_shell_command(
            str(args.get("command", "")), shell=kernel._gate._shell, workspace=str(kernel._env.workspace.primary),
            home=os.path.expanduser("~")).is_read_only
    elif getattr(tool, "action_class", None) is ActionClass.OUTBOUND:
        state.commands = True


# ------------------------------------------------------------------ 끝
def type_mismatch(type_no: int, state: State) -> bool:
    """설계서 "유형" 표의 끝난 뒤 사실과 어긋나는가. 글 가공·만들기는 코드로 가릴 수 없어 보지 않는다."""
    name = intent.TYPES[type_no]
    if name == "바로 답":
        return state.tools > 2
    if name in ("조사·비교", "판단·검토"):
        return state.changed_existing or state.created or state.commands
    if name == "원인 찾기":  # 확인 명령은 괜찮다
        return state.changed_existing or state.created
    if name == "고치기":
        return not state.changed_existing
    if name == "실행·정리":
        return not state.ran
    return False


def finish_run(kernel: Any, run: Any, text: str, *, answered: bool) -> str:
    """답 아래에 붙일 추측 한 줄을 돌려주고, 유형 어긋남은 번호로만 남긴다. 둘 다 대화 문맥에는 들어가지 않는다."""
    if not answered or not intent_hooks.enabled(kernel) or not run.intent.recorded:
        return ""
    types = {i.shown_type for i in intent_hooks.items(kernel).active()}
    if _setting(kernel, "type_check", True) and len(types) == 1:  # 섞인 일은 어느 항목의 도구인지 가를 수 없다
        type_no = next(iter(types))
        if type_mismatch(type_no, run.checks):
            kernel._observer.record_event(run.run_id, "type_mismatch", f"type={type_no}")
    if not run.intent.guesses or not text:
        return ""
    return "\n\n추측: " + redact("; ".join(run.intent.guesses))
