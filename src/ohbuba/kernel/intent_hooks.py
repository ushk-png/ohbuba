"""커널과 이해 기록(intent.py)을 잇는 곳. kernel/loop.py에는 부르는 줄만 둔다.

어떤 함수도 작업을 멈추지 않는다: 저장에 실패하면 운영 로그에 한 줄 남기고 넘어간다.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import re
from dataclasses import dataclass
from typing import Any

from ohbuba import workbench
from ohbuba.kernel import intent, methods, prohibit_hooks
from ohbuba.kernel.work_contract import NOTICE_HEAD, Requirement
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.readonly_shell import classify_shell_command
from ohbuba.safety.scope import Scope
from ohbuba.supervisor import meta_rules

TOOL_NAME = "intent_set"
PROMPT = intent.PROMPT
REMINDER_TEXT = ("아직 실행하지 않았습니다. 이해 기록이 없습니다. intent_set을 먼저 부르고 같은 호출을 다시 보내세요."
                 "(이 안내는 한 번만 합니다. 다시 보내면 그대로 진행합니다.)")
MIDRUN_REMINDER_TEXT = ("아직 실행하지 않았습니다. 작업 중 새 말이 온 뒤 이해 기록이 그대로입니다. 추가나 정정이면 intent_set을 부르고 "
                        "같은 호출을 다시 보내세요. 바뀔 것이 없으면 호출만 다시 보내세요.(이 안내는 한 번만 합니다.)")
MIDRUN_HINT = "추가나 정정이면 intent_set도 함께 부르세요(도구 없이 답하면 답 끝의 @@intent)."
_NOT_WRITES = frozenset({"plan_set", "ledger_record", TOOL_NAME})
_TEST_COMMAND = re.compile(r"\b(pytest|unittest|npm (run )?test|go test|cargo test|make test|jest|vitest)\b")


@dataclass
class State:
    """실행(run) 하나의 값."""

    recorded: bool = False
    path: str = "none"
    relation: str = ""
    guesses: tuple[str, ...] = ()
    line: str | None = None  # 마지막으로 본 숨은 줄(도구 기록이 없으면 실행 끝에 반영)
    reminded: bool = False
    reminder: str = REMINDER_TEXT  # 이번에 되돌린 호출에 붙일 글
    delivered: bool = False  # 이 실행에 작업 중 새 말이 전달됐다
    waiting: tuple[int, ...] = ()  # 전달했고 아직 기록과 잇지 않은 말의 번호
    nudge: bool = False  # 전달한 뒤 기록이 바뀌지 않았다: 다음 쓰기 전에 한 번 알린다
    edits: int = 0
    tests: int = 0
    risk: int = 0


# ------------------------------------------------------------------ 대화
def enabled(kernel: Any) -> bool:
    """이 대화에서 켜져 있는가. 대화의 첫 확인 때 정하고 새 대화까지 바꾸지 않는다(도구 목록·지시문 고정)."""
    ctx = kernel._active_context()
    if ctx.intent_on is None:
        ctx.intent_on = bool((kernel._config.raw.get("intent") or {}).get("enabled", True))
    return ctx.intent_on


def items(kernel: Any) -> intent.Items:
    ctx = kernel._active_context()
    if ctx.intent_items is None:
        ctx.intent_items = intent.Items()
    return ctx.intent_items


def new_conversation(kernel: Any) -> None:
    ctx = kernel._active_context()
    ctx.intent_on = ctx.intent_items = None


def store(kernel: Any) -> intent.Store:
    if kernel._intent_store is None:
        kernel._intent_store = intent.Store(kernel._observer.db)
    return kernel._intent_store


def _safe(kernel: Any, what: str, action: Any) -> Any:
    try:
        return action()
    except Exception as exc:  # noqa: BLE001 - 기록 때문에 작업이 멈추면 안 된다
        kernel._observer._log(f"이해 기록 {what} 실패: {type(exc).__name__}")
        return None


# ------------------------------------------------------------------ 숨은 줄과 기록
def visible(kernel: Any, text: str) -> str:
    return intent.split_hidden(text)[0] if enabled(kernel) else text


def strip(kernel: Any, run: Any, response: Any) -> Any:
    """숨은 줄을 뗀 응답을 돌려준다. 대화 문맥에는 부른 쪽이 원문을 그대로 넣는다."""
    if not enabled(kernel):
        return response
    text, line = intent.split_hidden(response.text or "")
    if line is None:
        return response
    run.intent.line = line
    return dataclasses.replace(response, text=text)


def record(kernel: Any, raw: Any, *, path: str = "tool") -> str:
    """기록 하나를 항목에 반영하고 저장한다. 돌려주는 글은 intent_set의 도구 결과다."""
    prohibit_hooks.declare(kernel, raw)  # 불분명한 금지의 대상(이해 기록을 꺼 두었어도 받는다)
    if not enabled(kernel):
        return "이해 기록이 꺼져 있습니다. 그대로 진행하세요."
    parsed = intent.parse(raw)
    if parsed is None:
        return "기록하지 못했습니다(relation은 새 일, 이어가기, 정정 중 하나). 다시 부르지 말고 작업을 진행하세요."
    run = kernel._run
    current = items(kernel)
    if run is not None and run.intent.delivered and run.intent.recorded and parsed["relation"] == "새 일":
        parsed = {**parsed, "relation": "이어가기"}  # 작업 중에 더해진 일이 남은 항목을 지우지 않게 한다
    with current.lock:  # 화면이 번호(row_id) 0인 항목을 읽지 않게, 저장해 번호를 받을 때까지 잡는다
        touched = current.apply(parsed)
        sync_requirements(kernel._session, current)
        if run is not None:
            state = run.intent
            state.recorded, state.path, state.relation = True, path, parsed["relation"]
            state.guesses = tuple(parsed["guesses"])
            state.nudge = False
            _safe(kernel, "저장", lambda: _save(kernel, run.run_id, touched))
    listed = "; ".join(f"{i.no}) {i.goal}" for i in current.active())
    return "기록했습니다." + (f" 지금 항목: {listed}" if listed else "")


def _save(kernel: Any, run_id: int, touched: list[intent.Item]) -> None:
    session, db = kernel._session, store(kernel)
    db.record(run_id, session.conversation_id, kernel._clock.time())
    db.save_items(run_id, session.conversation_id, touched)
    _link(kernel, kernel._run, [i.row_id for i in touched if not i.changed])


def _link(kernel: Any, run: Any, item_ids: list[int]) -> None:
    seqs, run.intent.waiting = list(run.intent.waiting), ()
    if seqs:
        store(kernel).link(run.run_id, kernel._session.conversation_id, seqs, item_ids)


def midrun_delivered(kernel: Any, run: Any, seq: int) -> str:
    """작업 중에 온 말 하나를 모델에게 전달할 때. 돌려주는 글은 그 말 아래에 덧붙인다."""
    if not enabled(kernel):
        return ""
    state = run.intent
    if not state.recorded and state.line is not None:
        record(kernel, state.line, path="line")  # 보내지 않게 된 답에 적혀 있던 기록
    state.line = None  # 이 뒤에 적은 줄만 새 말을 반영한 것으로 본다
    state.delivered, state.nudge = True, True
    state.waiting += (seq,)
    return MIDRUN_HINT


def sync_requirements(session: Any, current: intent.Items) -> None:
    """요구사항이 없던 요청은 기록의 항목으로 채운다(intent 표시). 일반 요구사항이 있으면 건드리지 않는다."""
    if session.general_requirements:
        return
    session.requirements = tuple(
        Requirement(id=i.no, text=i.goal, type=i.shown_type, risk=i.risk, order=n, intent=True)
        for n, i in enumerate(current.active(), start=1))


# ------------------------------------------------------------------ 빠졌을 때
def _is_write(kernel: Any, name: str, raw_args: str) -> bool:
    if name in _NOT_WRITES:
        return False
    try:
        prepared = kernel._tools.prepare(name, raw_args)
    except Exception:  # noqa: BLE001 - 인자가 틀린 호출은 어차피 실행되지 않는다
        return False
    if prepared.tool.action_class is ActionClass.READ:
        return False
    if name == "shell_run":
        return not classify_shell_command(
            str(prepared.args.get("command", "")), shell=kernel._gate._shell,
            workspace=str(kernel._env.workspace.primary), home=os.path.expanduser("~")).is_read_only
    return True


def hold_writes(kernel: Any, run: Any, calls: Any) -> frozenset[str]:
    """이번 응답의 쓰기 호출을 한 번만 되돌린다(돌려줄 호출 번호). 첫 쓰기 전에 기록이 없거나, 작업 중 새 말을
    전달한 뒤 기록이 바뀌지 않았을 때다. 되돌린 호출에 붙일 글은 run.intent.reminder."""
    state = run.intent
    if not enabled(kernel) or run.final_turn or any(c.name == TOOL_NAME for c in calls):
        return frozenset()
    missing = not state.recorded and not state.reminded and run.intent_fresh
    if not (missing or state.nudge):
        return frozenset()
    held = frozenset(c.id for c in calls if _is_write(kernel, c.name, c.arguments))
    if held:
        state.reminder = MIDRUN_REMINDER_TEXT if state.nudge else REMINDER_TEXT
        kind = "intent_midrun_reminder" if state.nudge else "intent_reminder"
        state.nudge = False
        state.reminded = state.reminded or not state.recorded  # 기록이 없어도 두 번 되돌리지 않는다
        kernel._observer.record_event(run.run_id, kind, f"calls={len(held)}")
    return held


# ------------------------------------------------------------------ 코드가 채우는 것
def note_call(run: Any, name: str, args: dict[str, Any], scope: str, current: intent.Items) -> None:
    """실행한 도구 하나에서 위험과 진행 규모를 센다."""
    risk = 0 if scope == Scope.READ.value else 1 if scope == Scope.REVERSIBLE.value else 2
    run.intent.risk = current.risk = max(run.intent.risk, risk)
    if name == "files_edit":
        run.intent.edits += 1
    elif name == "shell_run" and _TEST_COMMAND.search(str(args.get("command", ""))):
        run.intent.tests += 1


def _clarity(state: State, current: intent.Items) -> str:
    if not state.recorded:
        return "모름"
    if state.guesses:
        return "추측 있음"
    live = current.active()
    return "필수 칸 참" if live and all(i.shown_type and i.done_when for i in live) else "모름"


def _scale(run: Any) -> str:
    """임시 기준(2단계는 기록만 한다). 문턱은 바꿀 수 있고 동작에 쓰지 않는다."""
    state = run.intent
    if state.edits >= 2 and state.tests >= 2:
        return "수정·시험 반복"
    if run.tool_uses >= 8:
        return "읽기 정체" if not state.edits and any(n >= 3 for n in run.repeats.values()) else "호출 누적"
    return "짧음"


def _config_parts(kernel: Any) -> dict[str, Any]:
    table, gear = kernel._active_context().methods_on or (False, False)
    block = methods.prompt(gear, getattr(kernel._active_context(), "method_lines", None)) if table else ""
    instructions = (kernel._base_prompt + intent.PROMPT).encode("utf-8")
    extra = {"ask_rules": True} if kernel._active_context().ask_rules_on else {}  # 끄면 설정 번호가 전과 같다
    if getattr(kernel._session, "knowhow_link", False):
        extra["knowhow_link"] = True
    return {
        **extra,
        "instructions": hashlib.sha256(instructions).hexdigest()[:16],
        # 방법표를 켠 대화에서는 앞부분에 붙인 방법표 글의 지문, 끄면 빈 값. 표를 고치면 설정 번호가 달라진다
        "method_table": hashlib.sha256(block.encode("utf-8")).hexdigest()[:16] if block else "",
        "model": kernel._model_name,
        "supervisor": kernel._config.raw.get("supervisor") or {},
        "signals": {n: v for n, v in vars(meta_rules).items() if n.isupper() and isinstance(v, (int, float))},
    }


def finish_run(kernel: Any, run: Any) -> None:
    """실행이 끝날 때: 숨은 줄을 반영하고 조건·설정 번호를 적는다."""
    if not enabled(kernel):
        return
    state = run.intent
    if state.line is not None and (not state.recorded or state.waiting):
        record(kernel, state.line, path="line")
    _safe(kernel, "저장", lambda: _link(kernel, run, []))  # 기록이 따라오지 않은 말도 번호는 남긴다
    _safe(kernel, "저장", lambda: _finish(kernel, run))


def _finish(kernel: Any, run: Any) -> None:
    session, state, current, db = kernel._session, run.intent, items(kernel), store(kernel)
    live = current.active()
    for item in live:
        item.risk = max(item.risk, state.risk)  # 어느 항목의 도구인지는 가를 수 없어 실행 전체의 값을 적는다
        if run.method.item in (0, item.no):
            item.gear = max(item.gear, run.method.gear)
    now = kernel._clock.time()
    skilled = bool(session.task_skills or kernel._skills.required
                   or workbench.current_brief(session.conversation_id))
    db.record(
        run.run_id, session.conversation_id, now,
        relation=state.relation, path=state.path, guesses=list(state.guesses), reminded=int(state.reminded),
        start_kind="예약" if kernel._unattended is not None or session.kind == "scheduled" else "대화",
        procedure="스킬·작업카드" if skilled else "임시", risk=state.risk, clarity=_clarity(state, current),
        scale=_scale(run), config_no=db.config_no(_config_parts(kernel), now),
        knowhow=[*(line for lines in run.knowhow_shown.shapes.values() for line in lines),
                 *(f"- {text}" for text in getattr(getattr(run, "link", None), "added", {}).values())],
        skills=list(session.task_skills))
    db.save_items(run.run_id, session.conversation_id, live)


# ------------------------------------------------------------------ 화면
def view(kernel: Any) -> dict[str, Any] | None:
    if not enabled(kernel):
        return None
    current = items(kernel)
    with current.lock:  # record가 항목을 반영하고 저장하는 사이를 읽지 않는다
        live = current.active()
        if not live:
            return None
        return {
            "types": list(intent.TYPES),
            "show_list": len(live) >= intent.LIST_ITEMS or current.risk >= 2,
            "items": [{"id": i.row_id, "no": i.no, "goal": i.goal, "type": i.shown_type} for i in live],
        }


def edit(kernel: Any, data: dict[str, Any]) -> dict[str, Any]:
    """웹에서 유형 바꾸기(type), 빼기(remove), 합치기(merge). 답을 기다리지 않고, 다음 모델 호출부터 반영한다.
    답이 끝난 뒤에 바꾼 것은 다음 요청의 첫 모델 호출에 '이전 답의 항목'으로 한 번 알린다."""
    if not enabled(kernel):
        return {"ok": False, "error": "이해 기록이 꺼져 있습니다"}
    current, op = items(kernel), data.get("op")
    ids = [x for x in data.get("ids", []) if isinstance(x, int)] if isinstance(data.get("ids"), list) else []
    changed: list[intent.Item] = []
    with current.lock:
        was = next((i.shown_type for i in current.active() if ids and i.row_id == ids[0]), None)
        if op == "type" and len(ids) == 1 and isinstance(data.get("type"), int):
            item = current.set_type(ids[0], data["type"])
            changed = [item] if item else []
        elif op == "remove" and len(ids) == 1:
            changed = current.remove(ids[0])
        elif op == "merge":
            changed = current.merge(ids)
        if not changed:
            return {"ok": False, "error": "바꿀 항목이 없습니다. 화면을 새로 고침하세요"}
        running = kernel._run is not None  # 답이 끝난 뒤에 바꾼 것도 다음 요청의 첫 모델 호출에 한 번 알린다
        before = "" if running else "이전 답의 항목을 "  # 새 주제의 요청까지 따르라고 읽히지 않게 밝힌다
        tail = "" if running else " 이전 답의 항목이며, 지금 요청이 이어서 하는 일이 아니면 무시하세요."
        if op == "remove":
            current.notices.append(f"{NOTICE_HEAD} 사용자가 {before}항목을 뺐습니다: {changed[0].goal}. "
                                   + ("이 항목은 하지 마세요." if running else tail.strip()))
        elif op == "merge":
            current.notices.append(f"{NOTICE_HEAD} 사용자가 {before}항목을 하나로 합쳤습니다: {changed[0].goal}"
                                   + ("" if running else "." + tail))
        elif op == "type" and changed[0].shown_type != was:
            from ohbuba.kernel import methods_hooks  # methods_hooks가 이 모듈을 가져온다

            name = intent.TYPES[changed[0].shown_type]
            note = f"{NOTICE_HEAD} 사용자가 {before}항목의 유형을 바꿨습니다: {changed[0].goal} → {name}."
            if running and methods_hooks.settings(kernel)[0] and changed[0].shown_type:
                note += f" 이제부터 방법표의 '{name}' 줄을 따르세요."
            current.notices.append(note + tail)
        sync_requirements(kernel._session, current)
    _safe(kernel, "저장", lambda: store(kernel).save_items(kernel.last_run_id or 0, kernel._session.conversation_id, changed))
    return {"ok": True}


def take_notices(kernel: Any) -> list[str]:
    """실행 중에 사용자가 바꾼 것(모델 호출 앞에서 대화 끝에 붙인다)."""
    if not enabled(kernel):
        return []
    current = items(kernel)
    with current.lock:
        taken, current.notices = current.notices, []
    return taken
