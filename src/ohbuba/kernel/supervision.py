"""감독관 호출을 뒤에서 돌린다(설계서 6단계). 대화형 작업은 감독관을 기다리지 않는다.

호출만 별도 스레드에서 하고, 결과를 대화에 붙이는 일은 작업 스레드가 다음 모델 호출 전에(poll) 한다. 작업이 먼저 끝나면
스레드가 사용자에게 알리고, 모델에게는 같은 대화의 다음 요청 때 한 번 전한다(start_run). 중지, 대화 전환, 종료 때는 남은
호출의 결과를 버린다(이미 낸 비용은 기록한다). 실패하면 조용히 넘어간다.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import threading
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ohbuba.context import estimate_messages_tokens
from ohbuba.kernel import notice_cards, stall_notice, supervisor_hooks
from ohbuba.models.base import ModelRequest, Usage
from ohbuba.models.provider import effective_effort
from ohbuba.models.recovery import BILLED_KINDS
from ohbuba.pricing import call_cost_usd
from ohbuba.supervisor import checkpoint_rules as rules

PURPOSE = "supervisor"  # 호출 기록의 용도. 비용은 실행·하루 합계에 들어가고 작업 토큰 한도에서는 뺀다


@dataclass
class Outcome:
    """감독관 답을 읽은 결과. 글은 모두 코드가 만든 것이거나 사용자 화면에만 가는 것이다."""

    lines: Sequence[str] = ()  # 사용자에게 보일 줄
    note: str = ""  # 주 모델에게 줄 글(코드가 만든 문장)
    card: str = ""
    reinforce: bool = False  # [보강하기]를 보일 것인가
    on_injected: Callable[[], None] | None = None  # 실행 중에 대화에 붙였을 때


@dataclass
class Job:
    kind: str
    run: Any
    run_id: int
    session_id: str
    conversation_id: str
    channel: str | None
    request: ModelRequest
    estimate: float
    parse: Callable[[str], Outcome | None]  # 작업 상태를 읽지 않는다(시작할 때 값을 잡아 둔다)
    after_answer: bool = False
    outcome: Outcome | None = None
    done: bool = False
    run_over: bool = False
    dropped: bool = False
    delivered: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)
    thread: threading.Thread | None = None


class Supervision:
    def __init__(self, kernel: Any) -> None:
        self._k = kernel
        self._jobs: list[Job] = []
        self._late: dict[str, list[str]] = {}  # 대화 id → 다음 요청 때 모델에게 줄 글
        self._told: set[tuple[str, str]] = set()  # (대화, 조언의 지문): 같은 조언을 되풀이하지 않는다
        self._lock = threading.Lock()

    # ------------------------------------------------------------ 시작
    def start(self, run: Any, kind: str, messages: list[dict[str, Any]], parse: Callable[[str], Outcome | None], *,
              after_answer: bool = False, wait: bool = False) -> bool:
        """예산 안이면 호출을 띄운다(wait면 이 스레드에서 끝까지). 띄웠으면 True."""
        kernel = self._k
        table = kernel._config.price_table(kernel._model_name)
        if table is None:
            return False
        estimate = call_cost_usd(estimate_messages_tokens(messages), 0, rules.ESTIMATE_OUTPUT_TOKENS, table) or 0.0
        today = kernel._spent_today()
        if (today is not None and today + estimate > kernel._config.daily_usd) or not run.review.budget.reserve(
                estimate, completion=after_answer):
            self._event(run.run_id, f"{kind}_skipped", '{"reason": "cost_cap"}')
            return False
        request = ModelRequest(
            messages=messages, tools=[], conv_id=str(uuid.uuid4()), model=kernel._model_name, purpose=PURPOSE,
            reasoning_effort=effective_effort(kernel._provider, kernel._model_name, rules.EFFORT, start=""),
            timeout_sec=rules.TIMEOUT_SEC)
        session = kernel._session
        job = Job(kind, run, run.run_id, session.session_id, session.conversation_id, kernel.turn_origin[0], request,
                  estimate, parse, after_answer=after_answer, run_over=after_answer and not wait)
        with self._lock:
            self._jobs.append(job)
        if wait:
            job.delivered = True  # 부른 쪽이 parse에서 바로 받는다
            self._work(job, table)
        else:
            job.thread = threading.Thread(target=self._work, args=(job, table), name=f"ohbuba-{kind}", daemon=True)
            job.thread.start()
        return True

    # ------------------------------------------------------------ 호출(별도 스레드: 대화와 실행 상태를 바꾸지 않는다)
    def _work(self, job: Job, table: Any) -> None:
        outcome: Outcome | None = None
        try:
            outcome = self._call(job, table)
        except Exception as exc:  # noqa: BLE001 - 감독 실패가 작업을 막지 않는다
            self._event(job.run_id, f"{job.kind}_error", type(exc).__name__)
        with job.lock:
            job.outcome, job.done = outcome, True
            if job.run_over:
                self._deliver_late(job)

    def _call(self, job: Job, table: Any) -> Outcome | None:
        kernel, request = self._k, job.request
        model = getattr(kernel._model, "_inner", kernel._model)  # 다시 시도·일시 정지가 없는 원래 모델
        started, mono = kernel._clock.time(), kernel._clock.monotonic()
        status, text = "ok", None
        try:
            response = model.complete(request)
            usage, text = response.usage, response.text or ""
        except Exception as exc:  # noqa: BLE001
            status = str(getattr(exc, "kind", "") or type(exc).__name__)
            billed = status in BILLED_KINDS  # 서버가 처리했을 수 있다: 입력 토큰을 추정해 예산에 넣는다
            usage = Usage(input_tokens=estimate_messages_tokens(request.messages) if billed else None,
                          output_tokens=0 if billed else None)
        cost = call_cost_usd(usage.input_tokens, usage.cached_tokens, usage.output_tokens, table)
        job.run.review.budget.settle(job.estimate, cost)
        kernel._observer.record_call(
            run_id=job.run_id, session_id=job.session_id, conv_id=request.conv_id, purpose=PURPOSE,
            model=request.model, started_at=started, latency_sec=kernel._clock.monotonic() - mono, usage=usage,
            tool_calls=0, slow=False, cost_usd=cost, status=status)
        return None if text is None else job.parse(text)

    # ------------------------------------------------------------ 결과 붙이기
    def _fresh(self, job: Job) -> bool:
        """같은 조언을 이 대화에서 이미 전했으면 False."""
        if not job.outcome or not (job.outcome.note or job.outcome.lines):
            return bool(job.outcome)
        key = (job.conversation_id, hashlib.sha256((job.outcome.note or "\n".join(job.outcome.lines)).encode()).hexdigest())
        with self._lock:
            if key in self._told:
                return False
            self._told.add(key)
            return True

    def poll(self, run: Any) -> None:
        """작업 스레드가 다음 모델 호출 전에 부른다. 와 있는 결과 하나를 붙인다(오지 않았으면 기다리지 않는다)."""
        for job in self._mine(run.run_id):
            with job.lock:
                if not job.done or job.delivered:
                    continue
                job.delivered = True
                if job.dropped or not self._fresh(job):
                    continue
                out = job.outcome
                for line in out.lines:
                    stall_notice.notify_user(self._k, run, line)
                if out.card:
                    notice_cards.open_card(self._k, run, job.kind, out.card)
                if out.note:
                    supervisor_hooks.inject_notice(self._k, job.kind, out.note)
                    if out.on_injected is not None:
                        out.on_injected()
                    return

    def _deliver_late(self, job: Job) -> None:
        """job.lock을 잡고 부른다. 답이 이미 나갔다: 사용자에게 알리고 모델에게는 다음 요청 때."""
        if job.delivered:
            return
        job.delivered = True
        approver = self._k._approver
        verify_state = getattr(approver, "verify_state", None) if job.after_answer else None
        if job.dropped:
            if callable(verify_state):  # 버린 검토의 "검증 중" 표시는 거둔다
                with contextlib.suppress(Exception):
                    verify_state(job.run_id, "", False, job.channel)
            return
        fresh = self._fresh(job)
        out = job.outcome if fresh else None
        lines = list(out.lines) if out else []
        try:
            if callable(verify_state):
                verify_state(job.run_id, "\n".join(lines), bool(out and out.reinforce), job.channel)
            notify = getattr(approver, "notify", None)
            if callable(notify) and not callable(verify_state):
                for line in lines:
                    notify(line, job.channel)
        except Exception as exc:  # noqa: BLE001 - 화면 안내 오류가 작업을 멈추지 않는다
            logging.getLogger(__name__).warning("감독 알림 실패: %s", type(exc).__name__)
        if out and out.note:
            with self._lock:
                self._late.setdefault(job.conversation_id, []).append(out.note)

    # ------------------------------------------------------------ 실행과 대화의 끝
    def _mine(self, run_id: int) -> list[Job]:
        with self._lock:
            return [j for j in self._jobs if j.run_id == run_id and not j.after_answer]

    def finish(self, run: Any, *, stopped: bool) -> None:
        """실행이 끝날 때. 중지면 결과를 버리고, 아니면 와 있는 것은 지금, 남은 것은 끝나는 대로 알린다."""
        for job in self._mine(run.run_id):
            with job.lock:
                job.run_over = True
                job.dropped = job.dropped or stopped
                if job.done:
                    self._deliver_late(job)
        with self._lock:
            self._jobs = [j for j in self._jobs if not j.delivered]

    def start_run(self) -> None:
        """새 요청을 대화에 넣기 전. 늦게 온 조언을 같은 대화에만 한 번 넣는다."""
        with self._lock:
            notes = self._late.pop(self._k._session.conversation_id, [])
        for note in notes:
            supervisor_hooks.inject_notice(self._k, "verify", note)

    def discard(self, conversation_id: str | None = None) -> None:
        """대화를 바꾸거나(그 대화) 종료할 때(전부) 남은 호출의 결과를 버린다."""
        with self._lock:
            jobs = [j for j in self._jobs if conversation_id in (None, j.conversation_id)]
            if conversation_id is None:
                self._late.clear()
            else:
                self._late.pop(conversation_id, None)
        for job in jobs:
            with job.lock:
                job.dropped = True

    def wait(self, timeout: float = 5.0) -> None:
        """시험과 예약 정리용: 돌고 있는 호출을 기다린다."""
        with self._lock:
            threads = [j.thread for j in self._jobs if j.thread is not None]
        for thread in threads:
            thread.join(timeout)

    def _event(self, run_id: int, kind: str, detail: str) -> None:
        with contextlib.suppress(Exception):
            self._k._observer.note_event(run_id, kind, detail)
