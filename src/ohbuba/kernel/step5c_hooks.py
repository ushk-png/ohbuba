"""커널과 5단계 (다) 모듈을 잇는 얇은 연결 층. kernel/loop.py에는 부르는 줄만 둔다."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ohbuba.dbconn import fetchall
from ohbuba.kernel import intent_hooks, multi_item, supervisor_hooks
from ohbuba.safety.approval import action_hash
from ohbuba.safety.card_reduce_suggest import find_frequent_card_candidates
from ohbuba.safety.secrets import redact
from ohbuba.tools.files_move import detect_bulk_shell_move

TOOL_NAME = "files_move"
LIMIT_ENDINGS = frozenset({"time_limit", "cost_limit", "budget_limit", "step_limit", "limit_paused"})
PAUSE_ENDINGS = LIMIT_ENDINGS | {"paused"}
CONTINUE_MESSAGE = "남은 항목을 이어서 해 주세요."
DEFER_TEXT = (
    "아직 실행하지 않았습니다(거절이 아닙니다). 이 호출은 승인 카드가 필요해 뒤로 미룹니다. "
    "승인이 필요 없는 다른 남은 항목을 먼저 끝낸 뒤, 마지막에 같은 호출을 그대로 다시 하세요. "
    "남은 다른 항목이 없으면 바로 다시 호출하세요."
)


@dataclass
class State:
    """실행(run) 하나의 5단계 (다) 상태."""

    tracker: multi_item.ItemTracker = field(default_factory=multi_item.ItemTracker)
    denied: multi_item.DeniedActions = field(default_factory=multi_item.DeniedActions)
    core_notices: list[multi_item.CoreFileNotice] = field(default_factory=list)
    bulk_move_hinted: bool = False
    deferred_calls: list[dict[str, Any]] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)
    deferred: dict[str, str] = field(default_factory=dict)  # 뒤로 미룬 호출의 해시 → 보일 이름
    retried: set[str] = field(default_factory=set)


def enabled(kernel: Any) -> bool:
    """multi_item.enabled 설정. 대화 시작 때 한 번 정하고 대화 중에 바꾸지 않는다(도구 목록 고정)."""
    ctx = kernel._active_context()
    if ctx.multi_item_on is None:
        ctx.multi_item_on = bool((kernel._config.raw.get("multi_item") or {}).get("enabled", True))
    return ctx.multi_item_on


def new_conversation(kernel: Any) -> None:
    ctx = kernel._active_context()
    ctx.multi_item_on = None
    ctx.step5c_shown.clear()
    ctx.step5c_denied = ()


def _continuation_store(kernel: Any) -> multi_item.ContinuationStore:
    if getattr(kernel, "_continuation_store", None) is None:
        kernel._continuation_store = multi_item.ContinuationStore(kernel._observer.db)
    return kernel._continuation_store


def before_tool(kernel: Any, run: Any, name: str, args: dict[str, Any]) -> tuple[str | None, str | None]:
    """도구 실행 직전 검사.

    반환: (차단 메시지 또는 None, 안내 메모 또는 None).
    - 차단 메시지가 있으면 도구를 실행하지 않고 그 메시지를 도구 결과로 돌려준다(거절한 행동 재시도 차단).
    - 안내 메모가 있으면 도구 결과 끝에 덧붙인다(셸 5개 이상 이동 안내 등).
    """
    if not enabled(kernel):
        return None, None
    state: State = run.step5c
    if name == TOOL_NAME:  # 옮기기 전에 목록과 [중지]를 화면에 보인다
        kernel._env.on_move_batch = _viewer(kernel)

    # 1) 사용자가 거절한 행동을 다른 길로 다시 시도하는지 차단
    denied_hit = state.denied.match(name, args)
    if denied_hit is not None:
        why = f" (사유: {denied_hit.reason})" if denied_hit.reason else ""
        return (
            f"실행하지 않았습니다. 사용자가 앞서 거절한 행동({denied_hit.tool})과 같은 결과를 내는 재시도입니다{why}. "
            "다른 길로 같은 행동을 다시 시도하지 말고, 관계없는 남은 항목을 계속하거나 사용자의 사유를 반영한 다른 방법을 제안하세요.",
            None,
        )

    # 2) 셸로 5개 이상 파일 이동을 시도하면 한 번만 files_move 도구를 안내
    hint: str | None = None
    if name == "shell_run" and not state.bulk_move_hinted:
        cmd = str(args.get("command", ""))
        cnt = detect_bulk_shell_move(cmd)
        if cnt >= 5:
            state.bulk_move_hinted = True
            hint = (
                "참고: 5개 이상의 파일을 옮길 때는 이동 기록과 [중지]·[전체 되돌리기]를 지원하는 "
                "files_move 도구를 쓰는 것을 권합니다."
            )
    return None, hint


def _viewer(kernel: Any) -> Any:
    emit = kernel.move_emit  # 웹 화면이 있을 때만 붙는다
    if emit is None:
        return None
    return lambda batch: emit(batch.to_dict())


def work_items(kernel: Any) -> tuple[list[Any], list[multi_item.PlannedItem]]:
    """(이해 기록의 활성 항목, 수행·미루기 대상)."""
    active = intent_hooks.items(kernel).active() if intent_hooks.enabled(kernel) else []
    return active, multi_item.collect_work_items(kernel._session, active)


def announce(kernel: Any, run: Any) -> None:
    """항목을 알게 된 때 한 줄씩 알리고 기다리지 않는다(6개 이상이면 먼저 할 것, 관계없는 큰 일이면 새 대화)."""
    if not enabled(kernel) or kernel._unattended is not None:
        return
    active, items = work_items(kernel)
    if len(items) < 2:
        return
    shown = kernel._active_context().step5c_shown
    goals = tuple(i.goal for i in items)
    many = multi_item.suggest_priority_for_many(items)
    if many and ("many", goals) not in shown:
        shown.add(("many", goals))
        _say(kernel, run, many)
    new_conv = multi_item.suggest_new_conversation(active or items)
    if new_conv and "new_conversation" not in shown:  # 대화당 한 번
        shown.add("new_conversation")
        _say(kernel, run, new_conv)


def _say(kernel: Any, run: Any, text: str) -> None:
    notice = getattr(kernel._approver, "notice", None)
    if callable(notice):
        notice(text, delay_sec=0.0)
    else:  # 알림을 띄울 수 없는 승인자: 답 끝에 붙인다
        run.command_notes.append(text)


def defer(kernel: Any, run: Any, name: str, args: dict[str, Any], tool: Any) -> str | None:
    """승인 카드가 뜰 일을 한 번만 뒤로 미룬다. 미루면 모델에게 돌려줄 글, 아니면 None.

    조회(gate.would_card)만 하고 아무것도 허용하지 않는다. 다시 부른 호출은 그대로 게이트가 검토한다."""
    if not enabled(kernel) or kernel._unattended is not None:
        return None
    state: State = run.step5c
    digest = action_hash(name, args)
    if digest in state.deferred:
        state.retried.add(digest)
        return None
    items = work_items(kernel)[1]
    if len(state.deferred) >= len(items) - 1:  # 조금씩 바꿔 부르며 끝없이 미뤄지지 않게
        return None
    if not multi_item.should_defer_for_approval(
            would_pop_card=kernel._gate.would_card(tool, args, kernel._env),
            has_independent_pending=sum(not i.done for i in items) >= 2):
        return None
    said = [str(getattr(kernel._session, "turn_message", "") or ""), *map(str, kernel._session.midrun_texts),
            *map(str, kernel._session.user_texts[-1:])]
    if multi_item.states_order(" ".join(said)):  # 사용자가 말한 순서가 있으면 그것을 따른다
        return None
    state.deferred[digest] = f"{name} {args.get('path') or args.get('command') or ''}".strip()[:80]
    kernel._observer.record_event(run.run_id, "approval_deferred", name)
    return DEFER_TEXT


def resume_run(kernel: Any, run: Any) -> None:
    """/계속·/재개·저장해 둔 남은 항목으로 이어 가는 실행의 시작: 거절 목록을 넘기고 남은 항목을 대화 끝에 알린다."""
    if not enabled(kernel):
        return
    ctx = kernel._active_context()
    run.step5c.denied.carry(ctx.step5c_denied)
    store = _continuation_store(kernel)
    row = store.latest(kernel._session.conversation_id)
    if row is None:
        return
    if not ctx.step5c_denied:  # 다시 켠 뒤: 기록에서 거절 목록을 읽는다
        run.step5c.denied.carry(_saved_denials(kernel, row["run_id"]))
    store.mark_resumed(row["id"], run.run_id)
    lines = [f"- {i['no']}) {i['goal']}" for i in row["remaining_items"]]
    done = ", ".join(str(i["no"]) for i in row["done_items"])
    text = "[어부바 이어하기] 앞선 작업이 한도로 멈췄습니다. 끝낸 것으로 확인되지 않은 항목입니다:\n" + "\n".join(lines)
    if done:
        text += f"\n끝낸 항목 번호: {done}. 다시 하지 마세요."
    text += "\n이미 끝낸 일은 반복하지 말고, 사용자가 거절한 행동은 다른 방법으로도 다시 하지 마세요."
    supervisor_hooks.inject_notice(kernel, "continuation", text)


def _saved_denials(kernel: Any, run_id: int) -> list[multi_item.DeniedAction]:
    rows = fetchall(kernel._observer.db,
        "SELECT detail FROM events WHERE run_id = ? AND kind = 'denied_action' ORDER BY id", (run_id,))
    parsed = []
    for row in rows:
        try:
            parsed.append(json.loads(row["detail"]))
        except ValueError:
            continue
    return _from_plain(parsed)


def _plain(d: multi_item.DeniedAction) -> dict[str, Any]:
    return {k: v for k, v in asdict(d).items() if k != "strict"}


def _from_plain(rows: Any) -> list[multi_item.DeniedAction]:
    out: list[multi_item.DeniedAction] = []
    for data in rows if isinstance(rows, list) else ():
        try:
            out.append(multi_item.DeniedAction(
                tool=data["tool"], kind=data["kind"], targets=tuple(data["targets"]),
                raw_command=data.get("raw_command", ""), reason=data.get("reason", "")))
        except (KeyError, TypeError):
            continue
    return out


def denials(kernel: Any) -> list[dict[str, Any]]:
    """마지막 실행에서 거절한 행동(예약 실행 기록에 남길 모양). 비밀 값 모양은 가린다."""
    return json.loads(redact(json.dumps(
        [_plain(d) for d in kernel._active_context().step5c_last_denied], ensure_ascii=False)))


def carry_denials(kernel: Any, rows: Any) -> None:
    """이어 가는 예약 실행에 멈춘 실행의 거절 목록을 넘긴다."""
    kernel._active_context().step5c_carry = tuple(_from_plain(rows))


def stored(kernel: Any) -> bool:
    """이 대화에 이어 갈 남은 항목이 저장되어 있는가."""
    if not enabled(kernel):
        return False
    row = _continuation_store(kernel).latest(kernel._session.conversation_id)
    return bool(row and row["remaining_items"])


def new_request(kernel: Any, run: Any, message: str) -> None:
    """실행의 첫 사용자 말. `/계속`이 저장해 둔 남은 항목으로 시작한 실행이면 이어 가고,
    사용자의 새 요청이면 남은 항목과 거절 목록은 앞 요청의 것이라 닫는다."""
    if not enabled(kernel):
        return
    ctx = kernel._active_context()
    run.step5c.denied.carry(ctx.step5c_carry)
    ctx.step5c_carry = ()
    if message == CONTINUE_MESSAGE:
        resume_run(kernel, run)
        return
    store = _continuation_store(kernel)
    row = store.latest(kernel._session.conversation_id)
    if row is not None:
        store.mark_resumed(row["id"], 0)
    kernel._active_context().step5c_denied = ()


def record_denial(kernel: Any, run: Any, name: str, args: dict[str, Any], *, reason: str = "", expired: bool = False, carded: bool = True) -> None:
    """사용자가 카드를 거절했을 때 기록한다(시간 초과/미응답이나 카드 없는 규칙 차단은 기록하지 않는다)."""
    if not enabled(kernel) or expired or not carded:
        return
    run.step5c.denied.record(name, args, reason=reason)


def after_tool(kernel: Any, run: Any, name: str, args: dict[str, Any], *, ok: bool, data: Any = None) -> None:
    """도구 실행 직후: 요청에 없던 핵심 파일(인증, 설정, DB) 변경 감지(알림만, 묻지 않음)."""
    if not enabled(kernel) or not ok:
        return
    state: State = run.step5c
    if name == TOOL_NAME and data and kernel.move_emit is not None:
        kernel.move_emit(data)  # 끝난 상태로 고쳐 [전체 되돌리기]를 켠다
    touched: list[str] = []
    if name in ("files_edit", "files_delete"):
        p = str(args.get("path", "")).strip()
        if p:
            touched.append(p)
    elif name == "files_move":
        for entry in args.get("moves") or []:
            if isinstance(entry, dict):
                for k in ("src", "dst"):
                    if entry.get(k):
                        touched.append(str(entry[k]))
    if not touched:
        return
    req_parts = [str(getattr(kernel._session, "turn_message", "") or "")]
    req_parts.extend(str(m) for m in (getattr(kernel._session, "midrun_texts", ()) or ()))
    request_text = " ".join(req_parts)
    seen_paths = {n.path for n in state.core_notices}
    for path in touched:
        if path not in state.changed_files:
            state.changed_files.append(path)
        notice = multi_item.detect_unrequested_core_file_change(path, request_text)
        if notice is not None and notice.path not in seen_paths:
            state.core_notices.append(notice)
            seen_paths.add(notice.path)


def finish_run(kernel: Any, run: Any, ending: str) -> str:
    """실행 끝에 대화 끝 안내를 만든다(앞부분 지시문·도구 목록은 바꾸지 않는다)."""
    if not enabled(kernel):
        return ""
    state: State = run.step5c
    notes: list[str] = []

    # 1) 요청에 없던 핵심 파일 변경 알림
    for notice in state.core_notices:
        notes.append(notice.message)

    # 2) 항목을 늦게 알게 된 실행(답과 함께 온 이해 기록)의 제안. 그 밖에는 실행 중에 이미 알렸다
    announce(kernel, run)
    for digest, label in state.deferred.items():
        if digest not in state.retried:
            notes.append(f"승인이 필요해 뒤로 미룬 일은 실행되지 않았습니다: {label}. 필요하면 다시 말씀해 주세요.")

    ctx = kernel._active_context()
    ctx.step5c_last_denied = state.denied.entries
    ctx.step5c_denied = state.denied.entries if ending in PAUSE_ENDINGS else ()
    active_items, items = work_items(kernel)

    if ending in LIMIT_ENDINGS and items:
        done_nos = set(state.tracker.done_nos()) | {i.no for i in items if i.done}
        done_list = [{"no": i.no, "goal": i.goal} for i in items if i.no in done_nos]
        rem_list = [{"no": i.no, "goal": i.goal} for i in items if i.no not in done_nos]
        if rem_list:
            try:
                file_state = multi_item.workspace_file_snapshot(Path(kernel._env.workspace.primary), state.changed_files)
                _continuation_store(kernel).save(
                    run_id=run.run_id,
                    conversation_id=kernel._session.conversation_id,
                    created_at=kernel._clock.time(),
                    reason=ending,
                    done_items=done_list,
                    remaining_items=rem_list,
                    intent_version=len(active_items),
                    file_state=file_state,
                )
                notes.append(
                    f"끝낸 항목({len(done_list)}개)과 남은 항목({len(rem_list)}개)을 저장했습니다. "
                    "`/계속`이나 [이어 가기]로 이어 갑니다."
                )
                for d in state.denied.entries:  # 다시 켠 뒤에 이어 가도 거절한 행동을 알 수 있게
                    kernel._observer.record_event(run.run_id, "denied_action",
                                                  json.dumps(_plain(d), ensure_ascii=False))
            except Exception as exc:  # noqa: BLE001
                kernel._observer._log(f"이어하기 저장 실패: {type(exc).__name__}")

    # 3) 잦은 카드 줄이기 제안(기존 승인 기록과 규칙을 읽기만 함)
    try:
        gate = None if "card_reduce" in ctx.step5c_shown else getattr(kernel, "_gate", None)  # 대화당 한 번
        app_log = getattr(gate, "_approval_log", None)
        rules_store = getattr(gate, "_rules", None)
        if app_log is not None:
            rows = app_log.rows()[-200:]
            existing = rules_store.all() if rules_store is not None else ()
            suggestions = find_frequent_card_candidates(rows, existing)
            if suggestions:
                ctx.step5c_shown.add("card_reduce")
                notes.append(suggestions[0].message)
    except Exception:  # noqa: BLE001
        pass

    if not notes:
        return ""
    return "\n\n" + "\n".join(notes)
