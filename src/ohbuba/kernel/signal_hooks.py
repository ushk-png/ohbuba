"""작업 설계서 5단계 (나): 신호와 전환. 한 번의 모델 호출 앞에는 조치 하나만 한다.

순서는 설계서 표 그대로다: 위험·금지(각자 그 자리에서), 중단·미응답(커널), 오류 반복, 비용, 정체, 유형 전환, 계획.
오류 반복·같은 호출·진척 없음의 글은 이미 있는 알림(meta_notice)을 쓰고 여기서는 순서만 정한다.
모든 안내는 대화 끝에 붙고, 승인 카드를 만들지 않으며, 모델을 따로 부르지 않는다. kernel/loop.py에는 부르는 줄만 둔다.
"큰 작업이면 점검"은 감독관 연결(kernel/checkpoint_hooks.py)이 맡는다. 같은 차례에 신호 알림이 붙으면 점검 결과는 다음에 붙인다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from ohbuba.kernel import intent, intent_hooks, methods_hooks, prohibit_hooks, supervisor_hooks
from ohbuba.kernel.verify_status import is_build_command, is_test_command
from ohbuba.kernel.work_contract import NOTICE_HEAD
from ohbuba.safety.readonly_shell import classify_shell_command
from ohbuba.safety.secrets import redact
from ohbuba.supervisor import meta_rules

# 임시값(설계서): 기록을 보고 고친다. 여기 한 곳에만 둔다
PLAN_CALLS = 10
PLAN_CALLS_BUILD = 12  # 만들기·고치기
PLAN_CYCLES = 2  # 수정과 시험을 되풀이한 횟수
STALL_READS = 8
STALL_WINDOW = 4  # 마지막 이 횟수의 읽기에서 새 파일·주소·오류가 없으면 정체
NEAR_RATIO = 0.8
AGAIN_AFTER = 3  # 따르지 않으면 이 호출 수 뒤에 한 번 더 말한다
MAX_SWITCHES = 2
SKILL_FAILS = 2
FAILED_LINES = 5
OUTPUT_LINES = 15

_READS = frozenset({"files_read", "files_search", "web_fetch", "web_search", "doc_read"})
# meta_notice 알림의 순위. 작을수록 먼저. 표에 없는 것(근거 불일치, 압축 의심)은 맨 뒤
_META_RANK = {meta_rules.SAME_ERROR: 1, meta_rules.SAME_CALL: 3, meta_rules.NO_PROGRESS: 3, meta_rules.PLAN_STALL: 3}
_RANK_COST, _RANK_STALL, _RANK_SWITCH, _RANK_PLAN, _RANK_OTHER = 2, 3, 4, 5, 6

SKILL_STOP = ("아직 실행하지 않았습니다. 고친 뒤에도 같은 확인이 {n}번 실패해 스킬 절차가 맞지 않는 것으로 봅니다. 더 바꾸지 말고, "
              "지금까지 한 것과 실패한 확인을 알리고 스킬을 고칠지 사용자에게 물으세요.")


@dataclass
class Conversation:
    """대화 하나의 값(유형 전환 횟수)."""

    items: Any = None  # intent.Items.all 목록 객체: 새 일이면 바뀐다
    types: dict[int, int] = field(default_factory=dict)  # 항목 번호 → 마지막으로 본 유형
    switches: dict[int, int] = field(default_factory=dict)


@dataclass
class State:
    """실행(run) 하나의 값."""

    reads: int = 0
    seen: set[str] = field(default_factory=set)
    fresh: list[bool] = field(default_factory=list)  # 읽기마다 새것이 있었는가
    stall_told: list[int] = field(default_factory=list)  # 말한 때의 읽기 수
    cost_told: bool = False
    edited: bool = False  # 마지막 시험 뒤에 수정이 있었다
    cycles: int = 0
    plan_told: list[int] = field(default_factory=list)  # 말한 때의 호출 번호
    plan_gave_up: bool = False
    changed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)  # 실패한 명령과 까닭 한 줄
    last_output: str = ""
    checks: dict[str, list[Any]] = field(default_factory=dict)  # 확인 명령 → [실패 뒤 수정했는가, 센 횟수]
    skill_stopped: bool = False


def enabled(kernel: Any) -> bool:
    return bool((kernel._config.raw.get("signals") or {}).get("enabled", False))


def new_conversation(kernel: Any) -> None:
    kernel._active_context().signals = None


def _conversation(kernel: Any) -> Conversation:
    ctx = kernel._active_context()
    if ctx.signals is None:
        ctx.signals = Conversation()
    return ctx.signals


def _skill_in_use(kernel: Any) -> bool:
    return bool(kernel._session.task_skills or kernel._skills.required)


def _command_key(command: str) -> str:
    """같은 확인인지 견줄 때 쓰는 명령: 공백과 경로 표기를 정리한다."""
    return " ".join(command.replace("\\", "/").split()).replace(" ./", " ")


# ------------------------------------------------------------------ 도구 결과에서 모으기
def after_tool(kernel: Any, run: Any, name: str, args: dict[str, Any], text: str, *, ok: bool, wrote: bool) -> None:
    if not enabled(kernel):
        return
    state: State = run.signal
    target = redact(str(args.get("path") or args.get("url") or args.get("pattern") or args.get("query") or ""))
    if name in _READS:
        state.reads += 1
        key = f"{name}:{target}" if ok else f"error:{text.strip().splitlines()[0][:120] if text.strip() else name}"
        state.fresh.append(key not in state.seen)
        state.seen.add(key)
    if wrote and ok:
        state.edited = True
        for check in state.checks.values():
            check[0] = True
        if target and target not in state.changed:
            state.changed.append(target)
    if name != "shell_run":
        return
    command = redact(str(args.get("command", "")))
    checking = is_test_command(command) or is_build_command(command)  # 조회 명령의 종료 코드는 세지 않는다
    if is_test_command(command) and state.edited:
        state.cycles += 1
        state.edited = False
    if not ok:
        lines = redact(text).rstrip().splitlines()
        state.last_output = "\n".join(lines[-OUTPUT_LINES:])
        entry = f"{command[:120]} → {(lines[-1] if lines else '실패')[:120]}"
        if entry not in state.failed:
            state.failed = [*state.failed, entry][-FAILED_LINES:]
    if checking and _skill_in_use(kernel):
        _count_check(kernel, run, _command_key(command), ok)


def _count_check(kernel: Any, run: Any, key: str, ok: bool) -> None:
    state: State = run.signal
    if ok:
        state.checks.pop(key, None)
        return
    seen = state.checks.get(key)
    if seen is None:  # 처음 실패(재현)는 세지 않는다
        state.checks[key] = [False, 0]
        return
    if seen[0]:  # 고친 뒤에도 같은 확인이 실패했다
        seen[0], seen[1] = False, seen[1] + 1
        if seen[1] >= SKILL_FAILS and not state.skill_stopped:
            state.skill_stopped = True
            kernel._observer.record_event(run.run_id, "skill_step_failed", "")


def before_tool(kernel: Any, run: Any, name: str, args: dict[str, Any], tool: Any) -> str | None:
    """스킬 단계가 두 번 고쳐도 실패하면 더 바꾸지 않는다."""
    if not enabled(kernel) or not run.signal.skill_stopped:
        return None
    if name == "shell_run":
        if classify_shell_command(str(args.get("command", "")), shell=kernel._gate._shell,
                                  workspace=str(kernel._env.workspace.primary), home=os.path.expanduser("~")).is_read_only:
            return None
    elif getattr(tool, "action_class", None) is not None and tool.action_class.value == "read":
        return None
    return SKILL_STOP.format(n=SKILL_FAILS)


# ------------------------------------------------------------------ 신호 고르기
def _switch(kernel: Any, run: Any) -> tuple[str, Any] | None:
    """모델이 이해 기록의 유형을 바꿨으면 (전환 안내, 센 것을 적는 함수). 읽기만으로는 코드가 유형을 바꾸지 않는다.
    이번에 밀리면 적지 않아 다음 호출에서 다시 나온다."""
    if not methods_hooks.settings(kernel)[0] or not intent_hooks.enabled(kernel) or _skill_in_use(kernel):
        return None
    conversation, current = _conversation(kernel), intent_hooks.items(kernel)
    with current.lock:
        if conversation.items is not current.all:  # 새 일
            conversation.items, conversation.types, conversation.switches = current.all, {}, {}
        for item in current.active():
            old, new = conversation.types.get(item.no), item.shown_type
            if item.user_type is not None or not old or not new or old == new:
                if new:
                    conversation.types[item.no] = new
                continue
            count = conversation.switches.get(item.no, 0) + 1
            if count <= MAX_SWITCHES:
                def commit(item: Any = item, new: int = new, count: int = count) -> None:
                    conversation.switches[item.no], conversation.types[item.no] = count, new

                return (f"{NOTICE_HEAD} 항목 {item.no}: 이전 방법 끝, 지금부터 {intent.TYPES[new]}입니다. 앞에서 모은 근거는 "
                        "그대로 씁니다."), commit

            def stop(item: Any = item, old: int = old) -> None:
                item.type = old  # 세 번째부터는 자동으로 바꾸지 않는다
                kernel._observer.record_event(run.run_id, "switch_stopped", f"item={item.no}")

            if kernel._unattended is not None or kernel._session.kind == "scheduled":
                return (f"{NOTICE_HEAD} 항목 {item.no}의 방법이 세 번 바뀌려 합니다. 예약 실행이라 물을 수 없으니 이 항목은 "
                        "멈추고 지금까지 한 것과 바뀌려던 까닭을 기록해 답하세요."), stop
            return (f"{NOTICE_HEAD} 항목 {item.no}의 방법이 세 번 바뀌려 합니다. 자동 전환을 멈춥니다. 계속({intent.TYPES[old]}), "
                    "방법 고르기, 마치기 가운데 무엇으로 할지 사용자에게 물으세요."), stop
    return None


def _cost(kernel: Any, run: Any) -> str | None:
    if run.signal.cost_told:
        return None
    for kind, label in (("cost", "비용"), ("time", "시간")):
        cap = kernel._limits.limit(run, kind)
        if cap and kernel._limits.used(run, kind) >= cap * NEAR_RATIO:
            return (f"{NOTICE_HEAD} {label}이 한도의 {NEAR_RATIO:.0%}에 가깝습니다. 끝낼 수 있는 항목부터 마무리하고, 남는 항목은 "
                    "남았다고 답에 적으세요.")
    return None


def _stall(run: Any) -> str | None:
    state: State = run.signal
    if state.reads < STALL_READS or any(state.fresh[-STALL_WINDOW:]) or len(state.stall_told) >= 2:
        return None
    if state.stall_told and state.reads < state.stall_told[-1] + STALL_WINDOW:
        return None
    return (f"{NOTICE_HEAD} 읽기·검색 {state.reads}번 가운데 마지막 {STALL_WINDOW}번에서 새 파일, 주소, 오류가 없었습니다. "
            "더 찾지 말고 지금 있는 것으로 정리하세요.")


def _plan(kernel: Any, run: Any) -> str | None:
    state: State = run.signal
    if kernel._session.plan is not None or state.plan_gave_up:
        return None
    types = {intent.TYPES[i.shown_type] for i in intent_hooks.items(kernel).active()} if intent_hooks.enabled(kernel) else set()
    limit = PLAN_CALLS_BUILD if types & {"만들기", "고치기"} else PLAN_CALLS
    if run.tool_uses <= limit and state.cycles < PLAN_CYCLES:
        return None
    if state.plan_told and run.calls < state.plan_told[-1] + AGAIN_AFTER:
        return None
    if len(state.plan_told) >= 2:
        state.plan_gave_up = True
        kernel._observer.record_event(run.run_id, "plan_skipped", "")
        return None
    lines = [f"{NOTICE_HEAD} 일이 길어졌습니다. plan_set으로 남은 계획을 세우고 이어 가세요."]
    if state.changed:
        lines.append("바꾼 파일: " + ", ".join(state.changed[:10]))
    if state.failed:
        lines.append("실패한 것: " + state.failed[-1])
    return "\n".join(lines)


def take(kernel: Any, run: Any, meta_ready: list[str]) -> list[str]:
    """이번 모델 호출 앞의 조치 하나를 고른다. meta_ready는 보낼 수 있는 기존 알림 종류이고, 돌려주는 값은 그 가운데
    지금 보낼 것(0개나 1개)이다. 여기 신호가 이기면 직접 대화 끝에 붙인다. 밀린 신호는 다음 호출 때 다시 본다."""
    state: State = run.signal
    switch = _switch(kernel, run)
    candidates: list[tuple[int, str, str]] = [(_META_RANK.get(k, _RANK_OTHER), k, "") for k in meta_ready]
    for rank, kind, text in ((_RANK_COST, "cost", _cost(kernel, run)), (_RANK_STALL, "stall", _stall(run)),
                             (_RANK_SWITCH, "switch", switch[0] if switch else None), (_RANK_PLAN, "plan", _plan(kernel, run))):
        if text:
            candidates.append((rank, kind, text))
    if not candidates:
        return []
    rank, kind, text = min(candidates, key=lambda c: c[0])
    if not text:
        return [kind]
    if kind == "switch":
        switch[1]()
    elif kind == "cost":
        state.cost_told = True
    elif kind == "stall":
        state.stall_told.append(state.reads)
        kernel._observer.record_event(run.run_id, "read_stall", f"reads={state.reads}")
    elif kind == "plan":
        state.plan_told.append(run.calls)
    supervisor_hooks.inject_notice(kernel, "signal", redact(text))
    return []


# ------------------------------------------------------------------ 압축 뒤
def after_compaction(kernel: Any, run: Any) -> None:
    """압축 뒤 모델의 요약에 맡기지 않고 코드가 대화 끝에 다시 붙인다."""
    if not enabled(kernel):
        return
    text = carried(kernel, run)
    if text:
        supervisor_hooks.inject_notice(kernel, "signal", text)


def carried(kernel: Any, run: Any) -> str:
    state: State = run.signal
    session = kernel._session
    lines: list[str] = []
    live = intent_hooks.items(kernel).active() if intent_hooks.enabled(kernel) else []
    for item in live:
        done = f" · 완료 조건: {item.done_when}({item.done_source or '출처 없음'})" if item.done_when else ""
        lines.append(f"- 항목 {item.no}: {item.goal} · 지금 방법: {intent.TYPES[item.shown_type]}{done}")
    switches = _conversation(kernel).switches
    if switches:
        lines.append("- 방법 전환 횟수: " + ", ".join(f"항목 {no} {n}번" for no, n in sorted(switches.items())))
    for rule in prohibit_hooks.active(kernel):
        lines.append(f"- 유효한 금지: {rule.label()}")
    for said in session.midrun_texts:
        lines.append(f"- 작업 중에 온 말(원문): {said}")
    if kernel._unattended is not None:
        lines.append("- 승인 범위: " + ", ".join(sorted(kernel._unattended.allowed)))
    else:
        mode = getattr(kernel._approver, "approval_mode", None)
        if mode:
            lines.append(f"- 승인 방식: {mode}")
    lines += [f"- 실패한 명령: {entry}" for entry in state.failed]
    if state.last_output:
        lines.append("- 마지막 실패 출력(끝부분):\n" + state.last_output)
    if not lines:
        return ""
    return redact(f"{NOTICE_HEAD} 대화를 줄였습니다. 아래는 코드가 그대로 다시 붙인 것입니다.\n" + "\n".join(lines))
