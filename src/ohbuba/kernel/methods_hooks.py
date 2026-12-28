"""커널과 방법표·기어(methods.py)를 잇는 곳. kernel/loop.py에는 부르는 줄만 둔다.

방법표와 기어는 도구를 막거나 승인에 영향을 주지 않는다. 따랐는지는 기록만 한다.
"""

from __future__ import annotations

import math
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
GEAR3_MINUTES, GEAR3_USD = 30.0, 1.0
NEAR_RATIO = 0.8


@dataclass
class State:
    """실행(run) 하나의 값."""

    gear: int = 0
    told: bool = False  # 기어의 순서를 대화 끝에 붙였다
    caps: tuple[float, float] | None = None  # 기어 3: 시작할 때의 상한(초, $). 설정을 바꿔도 이 값을 따른다
    start_elapsed: float = 0.0  # 기어 3을 시작한 때의 실행 시간과 비용
    start_cost: float = 0.0
    wrap: str = ""  # 기어 3: 80%에 닿은 상한(time, cost)
    resumed: bool = False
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
        ctx.method_lines = _applied_lines(kernel)
    return ctx.methods_on


def _applied_lines(kernel: Any) -> dict[str, list[str]]:
    """사용자가 적용한 고친 줄. 방법 비교가 꺼져 있으면 처음 표 그대로다."""
    if not (kernel._config.raw.get("compare") or {}).get("enabled", False):
        return {}
    from ohbuba.compare import method_lines

    try:
        return {intent.TYPES[n]: c for n, c in method_lines.active(ohbuba_home()).items()}
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        kernel._observer._log(f"방법표 고친 줄을 읽지 못함: {type(exc).__name__}")
        return {}


def table_text(kernel: Any, gear: bool) -> str:
    return methods.prompt(gear, getattr(kernel._active_context(), "method_lines", None))


def new_conversation(kernel: Any) -> None:
    ctx = kernel._active_context()
    ctx.methods_on, ctx.gear = None, 0


def prompt_parts(kernel: Any) -> list[str]:
    table, gear = settings(kernel)
    return [table_text(kernel, gear)] if table else []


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
def gear3_caps(config: Any) -> tuple[float, float]:
    """지금 설정의 기어 3 상한(초, $). 0 이하나 숫자가 아닌 값은 기본값을 쓴다."""
    raw = config.raw.get("gear3")
    block = raw if isinstance(raw, dict) else {}

    def number(key: str, default: float) -> float:
        value = block.get(key, default)
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0
        return float(value) if ok else default

    return number("max_minutes", GEAR3_MINUTES) * 60, number("max_usd", GEAR3_USD)


def limits_text(caps: tuple[float, float]) -> str:
    return f"{caps[0] / 60:g}분, ${caps[1]:g}"


def begin_run(kernel: Any, run: Any, *, resume: Any) -> None:
    if resume is not None:  # /재개·/계속: 올린 그 일을 이어 가는 것이라 기어를 잇는다(순서는 이미 대화에 있다)
        state = run.method
        state.gear, state.told = kernel._active_context().gear, True
        if getattr(resume, "gear3", None) is not None:  # /재개는 남은 만큼, /계속은 쓴 것을 0으로 받아 한 번 더
            sec, usd, used_sec, used_usd = resume.gear3
            state.gear, state.caps = 3, (sec, usd)
            state.start_elapsed, state.start_cost = resume.elapsed - used_sec, -used_usd
            state.resumed = True
    if not getattr(kernel, "repro_swept", False):  # 지난번에 남은 재현 파일은 처음 일할 때 지운다
        kernel.repro_swept = True
        _safe(kernel, "정리", lambda: methods.clean(_manifests(), _gone))


def user_said(kernel: Any, run: Any, text: str) -> None:
    """사용자가 직접 한 말에서만 올린다. 모델, 외부 글, 예약은 올리지 못한다."""
    if not settings(kernel)[1] or _scheduled(kernel):
        return
    said = origin.user_text(text or "")
    gear = methods.wants_gear(said)
    state = run.method
    if gear > state.gear:  # 작업 중의 말로는 내려가지 않는다
        state.gear, state.told = gear, False
        state.item = methods.chosen_item(said)
        if gear == 3:
            state.caps = gear3_caps(kernel._config)
            state.start_elapsed = kernel._elapsed(run)
            state.start_cost = kernel._observer.spend_usd_for_run(run.run_id)


def take_notices(kernel: Any, run: Any) -> list[str]:
    state = run.method
    notes: list[str] = []
    if state.resumed:
        state.resumed = False
        notes.append(methods.GEAR3_RESUME.format(limits=limits_text(state.caps)))
        run.command_notes.append(methods.gear_started(3, limits_text(state.caps)))
    if state.gear and not state.told:
        state.told = True
        limits = limits_text(state.caps) if state.caps else ""
        run.command_notes.append(methods.gear_started(state.gear, limits))  # 무엇으로 했는지 답 끝에 한 줄
        skilled = bool(kernel._session.task_skills or kernel._skills.required)
        note = {1: methods.GEAR_NOTE, 2: methods.GEAR2_NOTE,
                3: methods.GEAR3_NOTE.format(limits=limits)}[state.gear]
        note += methods.GEAR_SKILL_LINE if skilled else ""
        if state.item:
            note += f"\n사용자가 고른 것은 항목 {state.item}입니다."
        notes.append(note)
    if state.caps and not state.wrap:
        for kind in ("time", "cost"):
            cap = kernel._limits.limit(run, kind)
            if cap is not None and cap > 0 and kernel._limits.used(run, kind) >= cap * NEAR_RATIO:
                state.wrap = kind
                notes.append(methods.GEAR3_WRAP)
                break
    return notes


def paused_gear3(kernel: Any, run: Any) -> tuple[float, float, float, float] | None:
    """멈춤에 남길 기어 3의 상한과 쓴 양."""
    state = run.method
    if state.caps is None:
        return None
    return (*state.caps, kernel._elapsed(run) - state.start_elapsed,
            kernel._observer.spend_usd_for_run(run.run_id) - state.start_cost)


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
    """답 아래 [더 깊게]. 평가 단추가 있는 답에만, 지금보다 높은 기어를 고르게 한다. 예약에는 붙이지 않는다."""
    if value and settings(kernel)[1] and run.method.gear < 3 and not _scheduled(kernel):
        value = {**value, "deeper": True, "gears": [g for g in (1, 2, 3) if g > run.method.gear],
                 "gear3": limits_text(gear3_caps(kernel._config))}
    return value


def _safe(kernel: Any, what: str, action: Any) -> None:
    try:
        action()
    except Exception as exc:  # noqa: BLE001 - 기록 때문에 작업이 멈추면 안 된다
        kernel._observer._log(f"방법표 {what} 실패: {type(exc).__name__}")
