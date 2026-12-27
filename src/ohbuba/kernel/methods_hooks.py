"""커널과 방법표·기어(methods.py)를 잇는 곳. kernel/loop.py에는 부르는 줄만 둔다.

방법표와 기어는 도구를 막거나 승인에 영향을 주지 않는다. 따랐는지는 기록만 한다.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ohbuba.config import ohbuba_home
from ohbuba.kernel import intent, intent_hooks, methods
from ohbuba.safety import origin
from ohbuba.safety.portshare import pid_dead

_WRITE_TOOLS = frozenset({"files_edit", "files_delete", "files_move"})


@dataclass
class State:
    """실행(run) 하나의 값."""

    gear: int = 0
    told: bool = False  # 기어 1의 순서를 대화 끝에 붙였다
    item: int = 0  # [더 깊게]로 고른 항목 번호(0은 없음)
    ran: bool = False  # 셸이나 시험을 한 번이라도 돌렸다
    wrote: bool = False  # 프로젝트 파일을 바꿨다
    wrote_first: bool = False  # 무엇도 돌려 보기 전에 바꿨다
    mark: int = 0  # 도구를 돌리기 직전의 산출물 장부 길이


def settings(kernel: Any) -> tuple[bool, bool]:
    """(방법표, 기어). 대화의 첫 확인 때 정하고 새 대화까지 바꾸지 않는다(앞부분 고정)."""
    ctx = kernel._active_context()
    if ctx.methods_on is None:
        raw = kernel._config.raw
        ctx.methods_on = (bool((raw.get("methods") or {}).get("enabled", False)),
                          bool((raw.get("gear") or {}).get("enabled", True)))
    return ctx.methods_on


def new_conversation(kernel: Any) -> None:
    ctx = kernel._active_context()
    ctx.methods_on, ctx.gear = None, 0


def prompt_parts(kernel: Any) -> list[str]:
    table, gear = settings(kernel)
    return [methods.prompt(gear)] if table else []


def _scheduled(kernel: Any) -> bool:
    return kernel._unattended is not None or kernel._session.kind == "scheduled"


def _manifests() -> Path:
    return ohbuba_home() / "repro"


def _owner(kernel: Any) -> str:
    """재현 파일 기록의 주인: 프로세스-대화. 동시에 도는 대화는 서로 다른 기록을 쓴다."""
    return f"{os.getpid()}-{re.sub(r'[^A-Za-z0-9_-]', '_', str(kernel._session.conversation_id))}"


def _gone(owner: str) -> bool:
    """주인 프로세스가 확실히 죽었는가. 알 수 없으면(Windows 등) 남긴다."""
    pid = owner.split("-", 1)[0]
    return pid.isdigit() and int(pid) != os.getpid() and pid_dead(int(pid))


# ------------------------------------------------------------------ 실행의 시작과 끝
def begin_run(kernel: Any, run: Any, *, resume: bool) -> None:
    if resume:  # /재개·/계속: 올린 그 일을 이어 가는 것이라 기어를 잇는다(순서는 이미 대화에 있다)
        run.method.gear, run.method.told = kernel._active_context().gear, True
    if not getattr(kernel, "repro_swept", False):  # 지난번에 남은 재현 파일은 처음 일할 때 지운다
        kernel.repro_swept = True
        _safe(kernel, "정리", lambda: methods.clean(_manifests(), _gone))


def user_said(kernel: Any, run: Any, text: str) -> None:
    """사용자가 직접 한 말에서만 올린다. 모델, 외부 글, 예약은 올리지 못한다."""
    if not settings(kernel)[1] or _scheduled(kernel):
        return
    said = origin.user_text(text or "")
    if methods.wants_deeper(said):
        run.method.gear, run.method.told = 1, False
        run.method.item = methods.chosen_item(said)


def take_notices(kernel: Any, run: Any) -> list[str]:
    state = run.method
    if not state.gear or state.told:
        return []
    state.told = True
    run.command_notes.append(methods.GEAR_STARTED)  # 무엇으로 했는지 답 끝에 한 줄
    skilled = bool(kernel._session.task_skills or kernel._skills.required)
    note = methods.GEAR_NOTE + (methods.GEAR_SKILL_LINE if skilled else "")
    if state.item:
        note += f"\n사용자가 고른 것은 항목 {state.item}입니다."
    return [note]


def before_tool(kernel: Any, run: Any) -> None:
    if settings(kernel)[0]:
        run.method.mark = len(kernel._env.artifacts.since(0))


def after_tool(kernel: Any, run: Any, name: str, prepared: Any, *, executed: bool) -> None:
    if not settings(kernel)[0]:
        return
    if not executed or prepared is None:
        return
    state = run.method
    if name == "files_edit":
        _safe(kernel, "기록", lambda: _note_repro(kernel, state.mark, str(prepared.args.get("path", ""))))
    if name == "shell_run":
        state.ran = True
    elif name in _WRITE_TOOLS and ".ohbuba" not in str(prepared.args.get("path", "")):
        state.wrote = True
        state.wrote_first = state.wrote_first or not state.ran


def _note_repro(kernel: Any, mark: int, raw: str) -> None:
    """파일 도구가 이번 호출에서 새로 만든 재현 파일만 어부바 것으로 적는다. 셸이 만든 파일은
    누가 만들었는지 가릴 수 없어(다른 대화, 사용자) 적지 않고 남긴다."""
    ws = kernel._env.workspace
    path = ws.resolve(raw, extra="write")
    if (ws.display(path), "생성") in kernel._env.artifacts.since(mark) and path.is_relative_to(
            methods.repro_dir(ws.primary)):
        methods.remember(_manifests(), ws.primary, path, _owner(kernel))


def finish_run(kernel: Any, run: Any, *, paused: bool) -> None:
    table, gear = settings(kernel)
    kernel._active_context().gear = run.method.gear
    if table:
        _safe(kernel, "기록", lambda: _record(kernel, run))
        if not paused:  # 이어 할 일이 남으면 재현 파일을 둔다
            _safe(kernel, "정리", lambda: methods.clean(_manifests(), lambda o: o == _owner(kernel)))


def _record(kernel: Any, run: Any) -> None:
    """방법을 따랐는지 세기만 한다(멈추지 않는다)."""
    if not intent_hooks.enabled(kernel):
        return
    types = {intent.TYPES[i.shown_type] for i in intent_hooks.items(kernel).active()}
    state = run.method
    if "고치기" in types and state.wrote_first:
        kernel._observer.record_event(run.run_id, "method_no_repro", "")
    if types == {"원인 찾기"} and state.wrote:
        kernel._observer.record_event(run.run_id, "method_cause_wrote", "")


def footer(kernel: Any, run: Any, value: dict[str, Any] | None) -> dict[str, Any] | None:
    """답 아래 [더 깊게]. 평가 단추가 있는 답에만, 이미 올려서 한 답과 예약에는 붙이지 않는다."""
    if value and settings(kernel)[1] and not run.method.gear and not _scheduled(kernel):
        value = {**value, "deeper": True}
    return value


def _safe(kernel: Any, what: str, action: Any) -> None:
    try:
        action()
    except Exception as exc:  # noqa: BLE001 - 기록 때문에 작업이 멈추면 안 된다
        kernel._observer._log(f"방법표 {what} 실패: {type(exc).__name__}")
