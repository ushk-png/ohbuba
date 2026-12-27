"""감독 도입 4단계: 막힘 알림과 진척 신호(감독관 설계서 Rev 1.18 4절 신호표, 12절 4단계).

- 사용자에게 보이는 알림(실행당 종류별 1회): 모델 호출 하나가 180초를 넘기면 "무응답", 이 실행의 동작이 자동 규칙이나
  승인 시간 만료로 거부되면 "거부". 기존 진행 줄 통로(`progress_event`)와 답 끝 상태 줄의 "주의"(`run.warn()`)에
  함께 남긴다(한도 80% 알림과 같은 방식).
  모델 대화에는 넣지 않는다(`inject_notice`를 쓰지 않는다). 작업을 멈추거나 판정을 바꾸지 않는다.
- 진척 신호(기록만, 화면 없음): 감사 표의 기존 `signal` 종류로 이름과 숫자만 남긴다. 진척 정체, 승인 대기 누적, 예산 지점.
- 모델 호출은 더하지 않는다. 문턱 값은 코드 상수다.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

UNRESPONSIVE_SEC = 180.0  # 모델 호출 하나가 이보다 오래 걸리면 알린다(2026-12-26 사용자 확정)
STALL_CALLS = 12  # 계획이 있는데 계획 항목 상태가 바뀌지 않은 모델 호출 수
APPROVAL_WAIT_SEC = 600.0  # 실행의 승인 대기 합계(초과하면 기록)
BUDGET_MARKS = (40, 90)  # 시간 또는 비용 한도의 비율(%)

UNRESPONSIVE_TEXT = "응답이 오래 걸리는 중이에요(3분 넘음). 작업은 아직 진행 중이에요."
AUTO_RULE_TEXT = "자동 규칙이 동작 하나를 막았어요({tool}). 작업은 계속해요."
APPROVAL_TIMEOUT_TEXT = "승인 시간이 지나 동작 하나를 실행하지 않았어요({tool})."
NOTICE_KIND = "stall_notice"  # 진행 줄의 종류 이름(화면은 종류와 상관없이 글을 보인다)

SIGNAL = "signal"  # 감사 표의 기존 종류(safety/signals.py와 같은 이름, 모양은 "이름:숫자")
STALL_SIGNAL = "progress_stall"
APPROVAL_WAIT_SIGNAL = "approval_wait"
BUDGET_SIGNAL = "budget_{mark}"

MAX_RUNS = 64  # 기억하는 실행 수 상한

# 감사 기록 거부 줄의 앞부분으로 가르는 분류
_TIMEOUT_PREFIX = "응답 없음(시간 초과"
_USER_PREFIXES = ("사용자가 ", "자동 모드: 고위험 작업이 많아 멈췄고 사용자가")
_BATCH_USER_PREFIX = "사용자가 묶음 카드"
_SCHEDULED_ASK_PREFIX = "예약 실행에서 하지 않음"
_LIMIT_PREFIX = "상한에 닿아"  # 승인 상한: 작업이 멈추고 멈춤 보고가 이유를 알린다


def _schedule(delay: float, fn: Callable[[], None]) -> Any:
    timer = threading.Timer(delay, fn)
    timer.daemon = True
    timer.start()
    return timer


# 시험이 가짜 타이머로 바꿀 수 있게 한 곳에 둔다. schedule(지연 초, 함수) -> cancel()이 있는 손잡이
schedule: Callable[[float, Callable[[], None]], Any] = _schedule


@dataclass
class _Run:
    noticed: set[str] = field(default_factory=set)  # 이미 알린 종류: unresponsive / denial
    signaled: set[str] = field(default_factory=set)  # 이미 기록한 신호 이름
    plan_mark: Any = None
    plan_seen: bool = False  # 이 실행에서 계획 상태를 처음 봤는가(처음 본 계획은 실행 전부터 있던 것이라 0회부터 센다)
    plan_calls_at_change: int = 0
    stalled: int | None = None  # 계획 항목이 STALL_CALLS 이상 그대로면 그 호출 수
    audit_cursor: int = 0  # 마지막으로 본 감사 줄 번호(실행 시작 때 값부터)
    audit_started: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


_runs: dict[int, _Run] = {}
_runs_lock = threading.Lock()


def _state(run_id: int) -> _Run:
    with _runs_lock:
        if run_id not in _runs and len(_runs) >= MAX_RUNS:
            _runs.pop(next(iter(_runs)))
        return _runs.setdefault(run_id, _Run())


def _run_id(run: Any) -> int | None:
    value = getattr(run, "run_id", None)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _progress(approver: Any, text: str) -> None:
    fn = getattr(approver, "progress_event", None)
    if callable(fn):
        try:
            fn(NOTICE_KIND, text)
        except Exception:  # 알림 실패가 작업을 막지 않는다
            pass


_warn_lock = threading.Lock()  # run.warn()은 "있는지 보고 덧붙임"이라 두 스레드가 겹치면 같은 줄이 두 번 들어갈 수 있다


def _warn(run: Any, text: str) -> None:
    """답 끝 상태 줄의 "주의"에 남긴다(limit_near와 같다). 진행 줄이 다음 단계에 덮여도 답에 남는다."""
    warn = getattr(run, "warn", None)
    if callable(warn):
        try:
            with _warn_lock:
                warn(text)
        except Exception:
            pass


def begin_run(kernel: Any, run: Any) -> None:
    """실행이 시작될 때 감사 줄 위치를 지금 마지막으로 둔다. 그 전의 거부 줄은 보지 않는다."""
    run_id = _run_id(run)
    if run_id is None:
        return
    state = _state(run_id)
    try:
        state.audit_cursor = int(kernel._audit.last_id())
    except Exception:
        state.audit_cursor = 0
    state.audit_started = True


def _conversation_id(kernel: Any) -> str | None:
    try:
        value = getattr(kernel._active_context().session, "conversation_id", None)
    except Exception:
        return None
    return value if isinstance(value, str) and value else None


# ---------------------------------------------------------------- 무응답
class _Watch:
    def __init__(self, kernel: Any, run_id: int) -> None:
        self.kernel = kernel
        self.run_id = run_id
        self.done = False
        self.lock = threading.Lock()
        self.handle: Any = None
        self.conv_id = _conversation_id(kernel)
        self.run: Any = None

    def fire(self) -> None:
        with self.lock:
            if self.done:
                return
            state = _state(self.run_id)
            with state.lock:
                if "unresponsive" in state.noticed:
                    return
                state.noticed.add("unresponsive")
            approver = self.kernel._approver
            gateway = approver if callable(getattr(approver, "use_state", None)) else getattr(approver, "gateway", None)
            use_state = getattr(gateway, "use_state", None)
            if self.conv_id and callable(use_state):  # 타이머 스레드는 대화에 묶여 있지 않아 이 호출의 대화로 묶는다
                with use_state(self.conv_id):
                    _progress(approver, UNRESPONSIVE_TEXT)
            else:
                _progress(approver, UNRESPONSIVE_TEXT)
            _warn(self.run, UNRESPONSIVE_TEXT)

    def cancel(self) -> None:
        with self.lock:  # 알리는 중이면 끝날 때까지 기다린 뒤 끝남으로 표시한다
            self.done = True
        handle = self.handle
        if handle is not None:
            with contextlib.suppress(Exception):
                handle.cancel()


@contextlib.contextmanager
def watch_model_call(kernel: Any, run: Any) -> Iterator[None]:
    """모델 호출 하나를 감싼다. 180초가 지나도 끝나지 않았으면 호출이 끝나기 전에 한 번 알린다.
    호출이 끝나거나 실패하거나 중지되어 빠져나오면 타이머를 반드시 해제한다."""
    run_id = _run_id(run)
    watch: _Watch | None = None
    if run_id is not None and "unresponsive" not in _state(run_id).noticed:
        watch = _Watch(kernel, run_id)
        watch.run = run
        try:
            watch.handle = schedule(UNRESPONSIVE_SEC, watch.fire)
        except Exception:
            watch = None
    try:
        yield
    finally:
        if watch is not None:
            watch.cancel()


# ---------------------------------------------------------------- 거부
def _denial_kind(kernel: Any, detail: str, approvals_before: int) -> str | None:
    """거부 줄 하나를 timeout / auto / None(알리지 않음)으로 가른다."""
    if detail.startswith(_LIMIT_PREFIX):
        return None
    if detail.startswith(_TIMEOUT_PREFIX):
        return "timeout"
    if detail.startswith(_SCHEDULED_ASK_PREFIX):  # 예약 실행: 정책 거부와 사용자 거절이 같은 앞부분이라 승인 기록으로 가른다
        entries = list(getattr(getattr(kernel, "_unattended", None), "approvals", []) or [])[approvals_before:]
        last = entries[-1] if entries else None
        if last is None:
            return "auto"
        if last.get("result") == "expired":
            return "timeout"
        return None if last.get("by") == "user" else "auto"
    if detail.startswith(_BATCH_USER_PREFIX):  # 예전 기록(과 항목 빼기): 묶음 카드는 시간 만료도 "사용자가 …거절함"으로 적었다
        return "timeout" if _expired(kernel) else None
    if detail.startswith(_USER_PREFIXES):
        return None
    return "auto"


def _expired(kernel: Any) -> bool:
    approver = getattr(kernel, "_approver", None)
    if getattr(approver, "last_outcome", None) == "expired":
        return True
    gateway = getattr(approver, "gateway", None)
    return getattr(gateway, "last_outcome", None) == "expired"


def approvals_mark(kernel: Any) -> int:
    return len(getattr(getattr(kernel, "_unattended", None), "approvals", []) or [])


def after_tool(kernel: Any, run: Any, name: str, approvals_before: int) -> None:
    """도구 하나를 처리한 뒤: 지난번 확인 뒤에 생긴 거부 줄만 보고 필요하면 알리고, 진척 신호를 살핀다."""
    run_id = _run_id(run)
    if run_id is None:
        return
    try:
        state = _state(run_id)
        if not state.audit_started:  # 실행 시작 표시가 없으면 지금부터 본다(그 전 줄은 보지 않는다)
            state.audit_cursor = int(kernel._audit.last_id())
            state.audit_started = True
        rows = kernel._audit.denials_after(state.audit_cursor)
        state.audit_cursor = max([state.audit_cursor, *[int(r["id"]) for r in rows]])
        for row in rows:
            if row["run_id"] is None or int(row["run_id"]) != run_id:
                continue  # 실행 번호가 없는 거부(웹 요청 거부 등)는 세지 않는다
            kind = _denial_kind(kernel, str(row["detail"] or ""), approvals_before)
            if kind is None:
                continue
            with state.lock:
                if "denial" in state.noticed:
                    break
                state.noticed.add("denial")
            tool = str(row["tool"] or name)
            text = APPROVAL_TIMEOUT_TEXT if kind == "timeout" else AUTO_RULE_TEXT
            _progress(kernel._approver, text.format(tool=tool))
            _warn(run, text.format(tool=tool))
            break
    except Exception:
        pass
    check_signals(kernel, run)


def notify_user(kernel: Any, run: Any, text: str) -> None:
    """고정 문구 한 줄을 진행 줄과 답 끝 "주의"에 남긴다."""
    _progress(kernel._approver, text)
    _warn(run, text)


# ---------------------------------------------------------------- 진척 신호
def stalled_calls(run: Any) -> int | None:
    """마지막 check_signals 기준으로 계획 항목이 정체 중이면 그 모델 호출 수."""
    run_id = _run_id(run)
    return None if run_id is None else _state(run_id).stalled


def _plan_mark(kernel: Any) -> tuple[Any, ...] | None:
    session = kernel._session
    plan = getattr(session, "plan", None)
    if plan is None:
        return None
    reqs = tuple((getattr(r, "id", None), getattr(r, "status", None)) for r in getattr(session, "general_requirements", ()) or ())
    return (getattr(plan, "goal", None), tuple(getattr(plan, "steps", ()) or ()), getattr(plan, "completed", None),
            getattr(session, "plan_status", None), reqs)


def _write_signal(kernel: Any, run_id: int, state: _Run, key: str, detail: str) -> None:
    with state.lock:
        if key in state.signaled:
            return
        state.signaled.add(key)
    with contextlib.suppress(Exception):
        kernel._audit.write(SIGNAL, run_id=run_id, detail=detail)


def check_signals(kernel: Any, run: Any) -> None:
    """진척 정체, 승인 대기 누적, 예산 지점을 살펴 실행당 한 번씩 기록한다. 아무것도 막지 않는다."""
    run_id = _run_id(run)
    if run_id is None:
        return
    try:
        state = _state(run_id)
        calls = int(getattr(run, "calls", 0) or 0)
        mark = _plan_mark(kernel)
        state.stalled = None
        if not state.plan_seen:
            state.plan_seen = True
            state.plan_mark = mark
            state.plan_calls_at_change = 0
        elif mark is None:
            state.plan_mark = None
        elif mark != state.plan_mark:
            state.plan_mark = mark
            state.plan_calls_at_change = calls
        elif calls - state.plan_calls_at_change >= STALL_CALLS:
            state.stalled = calls - state.plan_calls_at_change
            _write_signal(kernel, run_id, state, STALL_SIGNAL, f"{STALL_SIGNAL}:{calls - state.plan_calls_at_change}")

        waited = max(0.0, float(kernel._approval_wait()) - float(getattr(run, "wait_base", 0.0) or 0.0))
        if waited > APPROVAL_WAIT_SEC:
            _write_signal(kernel, run_id, state, APPROVAL_WAIT_SIGNAL, f"{APPROVAL_WAIT_SIGNAL}:{int(waited)}")

        limits = kernel._limits
        for percent in BUDGET_MARKS:
            for kind in ("time", "cost"):
                cap = limits.limit(run, kind)
                if cap is None or cap <= 0:
                    continue
                if limits.used(run, kind) >= cap * percent / 100:
                    key = BUDGET_SIGNAL.format(mark=percent)
                    _write_signal(kernel, run_id, state, key, f"{key}:{percent}")
                    break
    except Exception:
        pass
