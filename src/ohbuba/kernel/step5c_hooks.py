"""커널과 5단계 (다) 모듈을 잇는 얇은 연결 층. kernel/loop.py에는 부르는 줄만 둔다."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ohbuba.kernel import intent_hooks, multi_item
from ohbuba.safety.card_reduce_suggest import find_frequent_card_candidates
from ohbuba.tools.files_move import detect_bulk_shell_move

TOOL_NAME = "files_move"
LIMIT_ENDINGS = frozenset({"time_limit", "cost_limit", "budget_limit"})


@dataclass
class State:
    """실행(run) 하나의 5단계 (다) 상태."""

    tracker: multi_item.ItemTracker = field(default_factory=multi_item.ItemTracker)
    denied: multi_item.DeniedActions = field(default_factory=multi_item.DeniedActions)
    core_notices: list[multi_item.CoreFileNotice] = field(default_factory=list)
    bulk_move_hinted: bool = False
    deferred_calls: list[dict[str, Any]] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)


def enabled(kernel: Any) -> bool:
    """multi_item.enabled 설정. 대화 시작 때 한 번 정하고 대화 중에 바꾸지 않는다(도구 목록 고정)."""
    ctx = kernel._active_context()
    if ctx.multi_item_on is None:
        ctx.multi_item_on = bool((kernel._config.raw.get("multi_item") or {}).get("enabled", True))
    return ctx.multi_item_on


def new_conversation(kernel: Any) -> None:
    ctx = kernel._active_context()
    ctx.multi_item_on = None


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

    # 2) 일반 요구사항(경우 B)과 이해 기록 항목(경우 A) 모두에서 항목 점검(6개 이상 제안, 새 대화 제안, 이어하기 DB 저장)
    active_items = intent_hooks.items(kernel).active() if intent_hooks.enabled(kernel) else []
    work_items = multi_item.collect_work_items(kernel._session, active_items)
    many_msg = multi_item.suggest_priority_for_many(work_items)
    if many_msg:
        notes.append(many_msg)
    new_conv_msg = multi_item.suggest_new_conversation(active_items if active_items else work_items)
    if new_conv_msg:
        notes.append(new_conv_msg)

    if ending in LIMIT_ENDINGS and work_items:
        done_nos = set(state.tracker.done_nos()) | {i.no for i in work_items if i.done}
        done_list = [{"no": i.no, "goal": i.goal} for i in work_items if i.no in done_nos]
        rem_list = [{"no": i.no, "goal": i.goal} for i in work_items if i.no not in done_nos]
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
                    f"한도({ending})로 멈췄습니다. 끝낸 항목({len(done_list)}개)과 남은 항목({len(rem_list)}개)을 "
                    "기록 DB에 저장했으니 이어서 진행할 수 있습니다."
                )
            except Exception as exc:  # noqa: BLE001
                kernel._observer._log(f"이어하기 저장 실패: {type(exc).__name__}")

    # 3) 잦은 카드 줄이기 제안(기존 승인 기록과 규칙을 읽기만 함)
    try:
        gate = getattr(kernel, "_gate", None)
        app_log = getattr(gate, "_approval_log", None)
        rules_store = getattr(gate, "_rules", None)
        if app_log is not None and hasattr(app_log, "read"):
            rows = app_log.read(limit=200)
            existing = rules_store.list_rules() if rules_store is not None and hasattr(rules_store, "list_rules") else ()
            suggestions = find_frequent_card_candidates(rows, existing)
            if suggestions:
                notes.append(suggestions[0].message)
    except Exception:  # noqa: BLE001
        pass

    if not notes:
        return ""
    return "\n\n" + "\n".join(notes)
