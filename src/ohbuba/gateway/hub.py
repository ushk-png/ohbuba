"""게이트웨이: 채널 어댑터를 모아 커널과 잇는다. 커널은 어느 채널에서 왔는지 모른다.

- 출력: Sink로서 `deliver()`(출구 함수 finish()가 부른다)를 받아, 요청이 온 채널로만 보낸다.
- 승인: Approver로서 `ask()`로 카드를 연결된 모든 채널에 띄우고, 먼저 응답한 쪽만 유효하다.
- 입력: `submit()`이 사용자 메시지를 큐에 넣는다(한 번에 한 작업, 대기열 최대 3). 모르는 이벤트는 무시한다.
- 어댑터의 오류는 커널을 멈추지 않는다.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterator
from typing import Any

from ohbuba import telegram_auto_password
from ohbuba.clock import Clock, SystemClock
from ohbuba.errors import DISK_FULL_TEXT, is_disk_full
from ohbuba.gateway.base import ApprovalReply, ApprovalView, ChannelAdapter
from ohbuba.gateway.cards import (
    EXPIRED_TEXT,
    ApprovalPolicy,
    CardBroker,
    CardState,
    Reply,
    Risk,
    TaskWait,
    risk_of,
)
from ohbuba.gateway.conv_state import TaskState
from ohbuba.gateway.events import (
    AGENT_RESPONSE,
    APPROVAL_RESPONSE,
    ERROR,
    PROGRESS,
    USER_MESSAGE,
    Event,
    new_session_id,
)
from ohbuba.gateway.labels import conversation_label as make_label
from ohbuba.gateway.output import render_for_channel
from ohbuba.gateway.queue import MidrunNote, QueuedTask, RunSlots, TaskQueue
from ohbuba.gateway.registry import Capabilities, Entry, Registry, SecurityDecl
from ohbuba.kernel.exit import START_LINE, Response
from ohbuba.safety import modes as modes_mod
from ohbuba.safety.approval import Card, action_hash
from ohbuba.safety.scope import FEW_AUTO, Scope
from ohbuba.safety.secrets import redact

WAIT_OTHER_TEXT = "다른 대화가 실행 중이라 순서를 기다려요."  # 동시 실행 자리가 없어 이 대화의 대기열에서 기다린다(2F-54 PR 3)
BUSY_TEXT = "작업 중입니다. 대기열이 가득 차서 이 메시지는 받지 못했습니다. 잠시 뒤에 다시 보내세요."
INTERNAL_ERROR_TEXT = "내부 오류로 이 작업을 끝냈습니다. 다음 작업은 계속합니다. 되풀이되면 터미널에서 `ohbuba doctor`로 점검하세요."
POLL_SEC = 0.05
PHONE_AUTO_HOURS = 10  # 사용자가 확정한 값: 텔레그램에서 켠 자동 모드가 저절로 꺼지는 시간
NO_PASSWORD_TEXT = "자동 모드 암호가 아직 없습니다. 컴퓨터에서 먼저 암호를 정하세요(ohbuba telegram auto-password set)."


def blocked_text(left_sec: float) -> str:
    minutes = max(1, int(left_sec // 60) + (1 if left_sec % 60 else 0))
    return f"암호를 연속으로 틀려 자동 모드 켜기를 막았습니다. 약 {minutes}분 뒤에 다시 시도할 수 있습니다."


MODES = modes_mod.MODES
MODE_LABELS = modes_mod.MODE_LABELS
_IRREVERSIBLE_WORDS = ("삭제", "덮어쓰", "재시작", "관리자", "프로세스 종료", "전역", "작성자")


def classify_card(card: Card) -> str:
    """승인 카드의 분류(safety.scope.Scope 값). 게이트가 정한 분류를 쓰고, 분류 없이 만든 카드는 risk로 추정한다.

    추정할 수 없으면 unknown(카드가 뜨는 쪽)이다. 예전처럼 경고 수준을 '되돌릴 수 있음'으로 보지 않는다."""
    scope = getattr(card, "scope", "") or Scope.UNKNOWN.value
    if scope != Scope.UNKNOWN.value:
        return scope
    risk = risk_of(getattr(card, "risk", None))
    text = " ".join([card.title, card.command_text, card.impact, *card.reasons])
    if risk is Risk.EXTERNAL:
        return Scope.EXTERNAL.value
    if risk is Risk.HIGH or card.tool in ("files_delete",) or any(w in text for w in _IRREVERSIBLE_WORDS):
        return Scope.IRREVERSIBLE.value
    return Scope.UNKNOWN.value


def remind_text(card: Card, nth: int, waited_sec: float, left_sec: float) -> str:
    """원격 승인 카드 재알림 문구(번호와 시간만, 카드 내용은 다시 쓰지 않는다)."""
    left = max(0, int(left_sec // 60))
    when = f"약 {left}분 안에" if left >= 1 else "곧"  # 만료가 재알림과 겹치면(예: 간격 5분·만료 10분) "곧"
    return (f"승인 카드가 {max(1, int(waited_sec // 60))}분째 응답을 기다립니다({nth}번째 알림): {card.title[:60]}. "
            f"{when} 응답하지 않으면 실행하지 않습니다.")


def alert_text(left_sec: float) -> str:
    """폰으로 보내는 승인 카드 알림 문구. 카드의 제목·명령·파일 내용은 넣지 않는다."""
    left = max(0, int(left_sec // 60))
    when = f"약 {left}분 안에" if left >= 1 else "곧"
    return (f"컴퓨터의 승인 카드가 응답을 기다립니다. 컴퓨터에서 확인해 주세요. "
            f"{when} 응답하지 않으면 실행하지 않습니다.")


def _state_property(name: str, doc: str) -> property:
    """`Gateway.이름`을 활성 작업 상태의 같은 칸으로 잇는다(2F-54 PR 1b, 동작 불변)."""
    def get(self: Gateway) -> Any:
        return getattr(self._active_task_state(), name)

    def put(self: Gateway, value: Any) -> None:
        setattr(self._active_task_state(), name, value)

    return property(get, put, doc=doc)


class Gateway:
    # 작업 하나에 속한 상태는 TaskState에 있다. 지금은 상태가 하나뿐이다(PR 1b)
    _task_wait = _state_property("task_wait", "활성 작업의 승인 대기 합계")
    _choices = _state_property("choices", "활성 작업의 카드 번호별 사용자 선택")
    last_choice = _state_property("last_choice", "마지막 카드에서 고른 다른 선택지")
    last_reason = _state_property("last_reason", "마지막 거절 이유")
    last_outcome = _state_property("last_outcome", "마지막 카드 결과")
    last_skip = _state_property("last_skip", "마지막 확인을 묻지 않은 이유")
    last_card_id = _state_property("last_card_id", "마지막 카드 번호")
    last_channel = _state_property("last_channel", "마지막 카드를 답한 채널")
    last_local = _state_property("last_local", "마지막 카드를 이 컴퓨터에서 답했는가")
    stop_requested = _state_property("stop_requested", "중지 요청")
    _stop_task = _state_property("stop_task", "중지를 누른 때 실행 중이던 작업")
    queue = _state_property("queue", "활성 대화의 작업 대기열")
    waited_sec = _state_property("waited_sec", "활성 대화의 승인 대기 누적 시간")
    limit_reached = _state_property("limit_reached", "활성 대화가 닿은 승인 대기 상한의 이유")
    limit_info = _state_property("limit_info", "활성 대화의 상한 기록용 값")
    _origin = _state_property("origin", "활성 대화의 작업이 온 채널")
    progress_steps = _state_property("progress_steps", "활성 대화의 진행 단계 목록")
    _last_work = _state_property("last_work", "활성 대화의 마지막 작업 문구")
    progress_started = _state_property("progress_started", "활성 대화 작업의 시작 시각")

    def _default_state(self) -> TaskState:
        st = self.__dict__.get("_ts")
        if st is None:  # Gateway.__new__로 만든 시험용 껍데기도 같은 길을 쓴다
            st = self.__dict__["_ts"] = TaskState()
            self.__dict__["_task_states"] = [st]
        return st

    def _state_for(self, conversation_id: str | None) -> TaskState:
        """그 대화의 작업 상태. 따로 등록하지 않은 대화는 기본 상태를 쓴다(상한 1은 지금처럼 하나뿐)."""
        default = self._default_state()
        return self.__dict__.get("_conv_states", {}).get(conversation_id or "", default)

    def _scope_key(self) -> str:
        """작업 범위를 고른 대화의 번호: 이 스레드가 묶인 대화, 아니면 지금 활성 대화."""
        bound = getattr(self.__dict__.setdefault("_bound", threading.local()), "st", None)
        if bound is not None and bound.conversation_id is not None:
            return bound.conversation_id
        fn = self.__dict__.get("conversation_fn")
        return fn() if fn is not None else ""

    @property
    def scope_preset(self) -> str:
        """이 대화에서 사용자가 고른 작업 범위. 새 대화는 비어 있다(2F-54 PR 8a-2)."""
        return self._scopes.get(self._scope_key(), ("", ""))[0]

    @scope_preset.setter
    def scope_preset(self, value: str) -> None:
        self._scopes[self._scope_key()] = (value, self.scope_test_command if value else "")

    @property
    def scope_test_command(self) -> str:
        return self._scopes.get(self._scope_key(), ("", ""))[1]

    @scope_test_command.setter
    def scope_test_command(self, value: str) -> None:
        self._scopes[self._scope_key()] = (self.scope_preset, value)

    def _active_task_state(self) -> TaskState:
        """작업을 처리하는 스레드는 자기 대화의 상태(run_pending이 묶는다), 그 밖의 스레드는 활성 대화의 상태."""
        bound = getattr(self.__dict__.setdefault("_bound", threading.local()), "st", None)
        if bound is not None:
            return bound
        fn = self.__dict__.get("conversation_fn")
        return self._state_for(fn() if fn is not None else "")

    def register_conversation(self, conversation_id: str) -> TaskState:
        """대화 하나에 자기 작업 상태(자기 대기열 포함)를 따로 준다. 상한 2(PR 8)에서 새 대화가 쓴다."""
        st = TaskState(queue=TaskQueue(self._max_waiting, self.slots), conversation_id=conversation_id)
        self.__dict__.setdefault("_conv_states", {})[conversation_id] = st
        self._default_state()
        self.__dict__["_task_states"].append(st)
        return st

    def sync_conversation(self, old: str | None, new: str) -> None:
        """첫 대화가 아닌 컨텍스트가 만들어졌거나(old 없음) 대화 번호를 바꿨을 때, 그 대화의 작업 상태를 새 번호에 맞춘다(PR 8b)."""
        states = self.__dict__.setdefault("_conv_states", {})
        state = states.pop(old, None) if old is not None else None
        if state is None:
            self.register_conversation(new)
            return
        state.conversation_id = new
        states[new] = state

    def is_working(self, conversation_id: str) -> bool:
        """그 대화의 대기열에 실행 중이거나 기다리는 작업이 있는가."""
        queue = self._state_for(conversation_id).queue
        return queue.running is not None or queue.waiting() > 0

    def conversation_label(self, conversation_id: str | None = None) -> str:
        """카드·알림에 붙일 대화 표시. 대화가 하나뿐이면 빈 문자열(표시를 숨긴다)."""
        if len(self.conversations_fn()) < 2:
            return ""
        cid = self.conversation_fn() if conversation_id is None else conversation_id
        title = self.title_fn(cid) if self.title_fn is not None else ""
        return make_label(title, cid)

    def running_prefix(self) -> str:
        """원격 채널 알림 앞에 붙일 대화 표시. 일하는 대화가 둘 이상일 때만 값이 있다."""
        if sum(1 for st in self.task_states if st.queue.running is not None) < 2:
            return ""
        label = self.conversation_label()
        return f"[{label}] " if label else ""

    @property
    def task_states(self) -> tuple[TaskState, ...]:
        """지금 있는 작업 상태들(PR 1b에서는 정확히 1개)."""
        self._active_task_state()
        return tuple(self.__dict__["_task_states"])

    def __init__(
        self,
        *,
        clock: Clock | None = None,
        policy: ApprovalPolicy | None = None,
        max_waiting: int = 3,
        max_concurrent: int = 1,
        session_id: str | None = None,
        max_total_wait_min: float | None = None,
        midrun_apply: bool = True,
    ) -> None:
        self._clock = clock or SystemClock()
        self.policy = policy or ApprovalPolicy()
        self.session_id = session_id or new_session_id()
        self.channels = Registry("channel")
        self.attachment_handlers = Registry("attachment")  # C5가 형식별 처리기를 등록한다(자리만)
        self.commands = Registry("command")  # C4가 채널 명령을 등록한다(자리만)
        self._max_waiting = max_waiting
        self.midrun_apply = bool(midrun_apply)
        self.midrun_wired = False  # 커널이 중간 말을 꺼내 쓸 수 있는 환경에서만 True(독립 Gateway 시험은 기존 큐 그대로)
        self.midrun_prepare: Callable[[QueuedTask], tuple[str, tuple[str, ...]]] | None = None
        self.conversation_fn: Callable[[], str] = lambda: ""  # 지금 활성 대화 번호(cli가 커널에서 연결한다)
        self.conversations_fn: Callable[[], list[str]] = lambda: [""]  # 지금 있는 대화 번호들
        self.local_conversations_fn: Callable[[], int] = lambda: 1  # 컴퓨터 쪽 대화 수(폰 전용 대화 제외)
        self.title_fn: Callable[[str], str] | None = None  # 대화 번호 → 제목(표시에 쓴다)
        self.channel_scopes: dict[str, Callable[[], Any]] = {}  # 채널 → 그 채널 전용 대화에 묶는 함수(웹 실행이 넣는다)
        self.config_fn: Callable[[], Any] | None = None  # 지금 설정(자동 모드 경고의 한도 숫자)
        self.slots = RunSlots(max_concurrent)  # 대화들이 같이 쓰는 동시 실행 자리
        self.queue = TaskQueue(max_waiting, self.slots)
        self.broker = CardBroker(self.policy, self._clock)
        self._adapters: dict[str, ChannelAdapter] = {}
        self._remote: dict[str, bool] = {}
        self._allowed: dict[str, set[str]] = {}
        self.status: dict[str, str] = {}  # 채널 이름 → connected / error
        self._send_failed: set[str] = set()  # 보내기 실패로 오류가 된 채널(다음 보내기가 성공하면 되돌린다)
        self.errors: list[tuple[str, str]] = []  # (채널, 오류 종류)
        self.ignored = 0  # 무시한 이벤트 수(모르는 이벤트, 허용 밖 사용자, 시작 전 메시지)
        self.started_at: float | None = None
        self._cond = threading.Condition()
        self._active_task_state()  # 작업 상태는 이 안에 있다(대화별 상태 객체, 지금은 하나뿐 · 2F-54 PR 1b)
        self.approval_mode = modes_mod.DEFAULT_MODE  # 이 세션의 승인 모드. 웹 서버·CLI가 설정의 시작 값을 넣는다(자동은 저장하지 않는다)
        self.approval_default = modes_mod.DEFAULT_MODE
        self._phone_auto = ""  # 자동 모드를 켠 텔레그램 대화 번호(/new로 바뀌면 꺼진다)
        self._phone_auto_until = 0.0  # 켠 뒤 PHONE_AUTO_HOURS가 지나면 꺼진다(메모리에만 둔다)
        self.mode_recorder: Any = None  # 2F-35: (종류, 내용)을 감사 기록에 남기는 함수. CLI·웹 실행이 감사 기록을 만든 뒤 넣는다
        self._scopes: dict[str, tuple[str, str]] = {}  # 대화 번호 → (사용자가 고른 작업 범위, 허용할 테스트 명령). 메모리에만, 다시 시작하면 해제
        self.progress_listeners: list[Any] = []
        self.log: Any = None  # 운영 로그 출력(없으면 남기지 않음). CLI·웹 실행이 오류 출력을 넣는다
        self.schedule_running: str | None = None  # 지금 실행 중인 예약 이름(2B-5 상단 상태 '예약 실행 중')
        self._max_wait_sec = (max_total_wait_min if max_total_wait_min is not None
                              else self.policy.max_total_wait_min) * 60

    # ---------------------------------------------------------------- 연결
    def connect(self, name: str, adapter: ChannelAdapter, *, security: SecurityDecl | None = None,
                capabilities: Capabilities | None = None, remote: bool = False) -> Entry:
        adapter.name = name
        if hasattr(adapter, "gateway"):
            adapter.gateway = self  # 응답 전달과 중지를 위해 어댑터가 게이트웨이를 볼 수 있다
        entry = self.channels.register(name, adapter, security=security, capabilities=capabilities)
        self._adapters[name] = adapter
        self._remote[name] = remote
        self.status[name] = "connected"
        self._send_failed.discard(name)
        return entry

    def set_allowed_users(self, channel: str, user_ids: set[str] | None) -> None:
        """허용 사용자 목록. None이면 목록을 쓰지 않는다(로컬 채널)."""
        before = self._allowed.get(channel)
        if before is not None and before != {str(u) for u in user_ids or ()}:
            self.stop_phone_auto("허용 사용자 변경")  # 누가 /승인 자동을 칠 수 있는지가 바뀌었다
        if user_ids is None:
            self._allowed.pop(channel, None)
        else:
            self._allowed[channel] = {str(u) for u in user_ids}

    def trust_of(self, channel: str, claimed: str | None = None) -> str:
        entry = self.channels.get(channel)
        if entry is None:
            return "low"
        base = entry.security.trust_for(self._remote.get(channel, False))
        from ohbuba.gateway.registry import TRUST_LEVELS
        if claimed in TRUST_LEVELS:  # 이벤트가 알린 등급은 선언을 넘을 수 없다
            return min(base, claimed, key=TRUST_LEVELS.index)
        return base

    def start(self) -> None:
        """시작 시각을 기록하고 어댑터를 시작한다. 이 시각보다 오래된 메시지는 버린다."""
        self.started_at = self._clock.time()
        for name, adapter in self._adapters.items():
            self._safe(name, lambda a=adapter: a.start(self))
        self.broadcast(PROGRESS, {"text": "지금 시작됨"})

    def stop(self) -> None:
        for name, adapter in self._adapters.items():
            self._safe(name, adapter.stop)

    # ---------------------------------------------------------------- 입력
    def submit(self, event: Event | dict[str, Any]) -> str:
        """이벤트 하나를 받는다. 돌려주는 값: ignored / stale / run / queued / busy / 승인 응답 결과."""
        if not isinstance(event, Event):
            parsed = Event.from_dict(event)
            if parsed is None:
                self.ignored += 1
                return "ignored"
            event = parsed
        if self.started_at is not None and event.ts is not None and event.ts < self.started_at:
            self.ignored += 1
            return "stale"  # 시작 전에 쌓인 메시지: 오래된 명령이 나중에 실행되는 일을 막는다
        allowed = self._allowed.get(event.channel)
        if allowed is not None and (event.user_id is None or event.user_id not in allowed):
            self.ignored += 1
            return "ignored"  # 허용 목록 밖: 응답하지 않는다
        if event.kind == APPROVAL_RESPONSE:
            reply = self.respond(event.channel, ApprovalReply(
                str(event.payload.get("card_id", "")), bool(event.payload.get("approved")), event.user_id,
                str(event.payload.get("confirm", ""))), claimed_trust=event.trust)
            return reply.result
        if event.kind != USER_MESSAGE:
            self.ignored += 1
            return "ignored"
        attachments = tuple(event.payload.get("attachments") or ())
        text = str(event.payload.get("text", ""))
        when = "after" if str(event.payload.get("when", "now")) == "after" else "now"
        st = self._active_task_state()
        can_midrun = (
            self.midrun_apply
            and st.midrun_active
            and not self.schedule_running
            and not text.startswith("/")
            and when != "after"
        )
        if can_midrun and attachments and self.midrun_prepare is None:
            can_midrun = False
            self._send(event.channel, PROGRESS, {"text": "첨부가 있어 지금 작업이 끝난 뒤에 처리합니다.", "persist": True})
        if can_midrun:
            note: MidrunNote | None = None
            with self._cond:
                if st.midrun_active:
                    st.midrun_seq += 1
                    note = MidrunNote(
                        seq=st.midrun_seq,
                        task=QueuedTask(event.channel, event.user_id, text, attachments, when="now"),
                        changed_count=st.midrun_changes,
                    )
                    st.midrun.append(note)
                    self._cond.notify_all()
            if note is not None:
                self._send(event.channel, PROGRESS, {"text": f"진행 중인 작업에 반영합니다(#{note.seq}).", "persist": True})
                return "midrun"
        result = self.queue.submit(QueuedTask(event.channel, event.user_id, text, attachments, when=when))
        if result == TaskQueue.BUSY:
            self._send(event.channel, ERROR, {"code": "busy", "text": BUSY_TEXT})
        elif result == TaskQueue.QUEUED and self.queue.waiting_for_other:
            self._send(event.channel, PROGRESS, {"text": WAIT_OTHER_TEXT})
        elif result == TaskQueue.QUEUED:
            self._send(event.channel, PROGRESS, {"text": f"대기열에 넣었습니다({self.queue.waiting()}번째). 승인 카드가 떠 있으면 먼저 승인하거나 거절해야 앞의 작업이 끝납니다."})
        return result

    def channel_scope(self, channel: str) -> Any:
        """이 채널의 메시지·명령을 그 채널 전용 대화에서 처리하게 묶는다. 전용 대화가 없는 채널은 그대로."""
        fn = self.channel_scopes.get(channel)
        return fn() if fn is not None else contextlib.nullcontext()

    @contextlib.contextmanager
    def use_state(self, conversation_id: str) -> Iterator[None]:
        """이 스레드가 한 동안은 그 대화의 작업 상태로 일한다(2F-54 PR 8a-2). 다른 스레드는 영향이 없고, 끝나면 이전 묶음으로
        돌아간다. 커널의 `use_context`와 함께 거는 `kernel.context.bind_conversation`이 쓴다(쓰는 곳은 PR 8b)."""
        local = self.__dict__.setdefault("_bound", threading.local())
        before = getattr(local, "st", None)
        local.st = self._state_for(conversation_id)
        try:
            yield
        finally:
            local.st = before

    def _record_channel(self, st: TaskState, channel: str | None, user_id: str | None) -> None:
        if channel:
            st.mixed_channels.add(channel)
        is_remote = bool(channel and self._remote.get(channel, False)) or user_id == "web-remote"
        is_own = bool(channel and self._own_only(channel))
        if is_own and is_remote:
            st.mixed_telegram = True
            st.mixed_remote = True
        elif is_remote:
            st.mixed_remote = True
            st.mixed_remote_web = True

    def has_midrun(self) -> bool:
        st = self._active_task_state()
        with self._cond:
            return bool(st.midrun)

    def midrun_count(self) -> int:
        st = self._active_task_state()
        with self._cond:
            return st.midrun_seq

    def drain_midrun(self) -> list[MidrunNote]:
        st = self._active_task_state()
        with self._cond:
            notes = list(st.midrun)
            st.midrun.clear()
            for note in notes:
                self._record_channel(st, note.task.channel, note.task.user_id)
            return notes

    def note_midrun_change(self, count: int) -> None:
        st = self._active_task_state()
        with self._cond:
            st.midrun_changes = max(st.midrun_changes, int(count))

    def run_pending(self, handler: Callable[[QueuedTask], None]) -> None:
        """실행 중으로 올라온 작업을 하나씩 처리한다. 응답은 요청이 온 채널로 간다."""
        try:
            while self.queue.running is not None:
                task = self.queue.running
                st = self._active_task_state()
                self.__dict__.setdefault("_bound", threading.local()).st = st  # 이 스레드는 이 대화의 일을 한다
                self._origin = task.channel
                self.begin_task(task)
                with self._cond:
                    st.midrun_active = bool(
                        self.midrun_wired and self.midrun_apply
                        and not self.schedule_running and not task.text.startswith("/")
                    )
                failed = False
                try:
                    handler(task)
                except Exception as exc:  # 커널 밖(첨부 준비, 명령 처리 등)의 오류: 이 작업만 실패로 끝내고 다음 작업을 계속한다
                    failed = True
                    self._log(f"작업 처리 중 내부 오류({task.channel}): {type(exc).__name__}: {exc}")
                    text = DISK_FULL_TEXT if is_disk_full(exc) else INTERNAL_ERROR_TEXT  # 점검 B S12
                    self._send(task.channel, ERROR, {"code": "internal", "text": text})
                finally:
                    with self._cond:
                        st.midrun_active = False
                        leftover = list(st.midrun)
                        st.midrun.clear()
                    stopped = self.stop_requested or failed
                    if leftover:
                        if self.stop_requested:
                            text = f"대기 중이던 {len(leftover)}개를 취소했습니다."
                            for ch in dict.fromkeys(n.task.channel for n in leftover):
                                self.notify(text, ch)
                        else:
                            st.queue.prepend_waiting([n.task for n in leftover])
                            for ch in dict.fromkeys(n.task.channel for n in leftover):
                                cnt = sum(1 for n in leftover if n.task.channel == ch)
                                self.notify(f"앞 작업이 끝나 전달하지 못한 말 {cnt}개를 다음 작업으로 옮겼습니다.", ch)
                    self.queue.finish()
                    n = len(self.progress_steps)
                    paused = bool(self.progress_steps) and self.progress_steps[-1].get("kind") == "paused"
                    if paused and not stopped:
                        self.progress_event("paused_end", str(self.progress_steps[-1].get("text")))
                    else:
                        self.progress_event("stopped" if stopped else "done",
                                            ("내부 오류로 끝남" if failed else "중단됨") if stopped else f"{n}단계 완료")
        finally:
            self.__dict__.setdefault("_bound", threading.local()).st = None  # 이 스레드의 대화 묶음을 푼다

    def _log(self, line: str) -> None:
        """운영 로그 한 줄(비밀 가림). CLI·웹 실행이 log에 오류 출력을 넣는다(서비스면 가려서 돌려 쓰는 로그 파일)."""
        if self.log is None:
            return
        try:
            self.log.write(redact(line) + "\n")
            self.log.flush()
        except Exception:
            pass

    @property
    def origin(self) -> str:
        """지금 처리 중인(없으면 실행 중으로 올라온) 요청이 온 채널."""
        running = self.queue.running
        return running.channel if running is not None else self._origin

    def begin_task(self, task: QueuedTask | None = None) -> None:
        self._task_wait = TaskWait()
        self._choices.clear()  # 이 작업 상태의 것만 비운다
        self._last_work = ""
        self.progress_event("start", START_LINE)
        self.limit_reached = None
        self.limit_info = None
        st = self._active_task_state()
        with self._cond:
            st.midrun.clear()
            st.midrun_seq = 0
            st.midrun_changes = 0
            st.mixed_channels.clear()
            st.mixed_remote = False
            st.mixed_remote_web = False
            st.mixed_telegram = False
            if task is not None and hasattr(task, "channel"):
                self._record_channel(st, task.channel, getattr(task, "user_id", None))
            # 지난 작업(또는 쉬는 동안)의 중지는 지운다. 앞 작업이 끝나 이 작업이 실행 중으로 올라온 뒤에 들어온 중지는
            # 이 작업을 겨냥한 것이므로 남긴다(그 사이에 온 중지가 사라져 작업이 그대로 도는 일을 막는다).
            if task is None or self._stop_task is not task:
                self.stop_requested = False
            self._stop_task = None

    def request_stop(self, *, shown_to: str | None = None, conversation_id: str | None = None) -> int:
        """중지 버튼: 대기 중인 승인 카드는 거절하고, 커널은 다음 호출 전에 작업을 멈춘다.

        같은 시점에 사용자 메시지 대기열을 비우고(예약 작업은 건드리지 않는다) 비운 개수를 알린다. 중지 뒤에 온 메시지는
        지우지 않는다. 비운 개수를 돌려준다. shown_to 채널은 부른 쪽이 개수를 직접 보이므로 알림을 보내지 않는다(같은 줄이
        두 번 보이지 않게, 점검 A 낮음 5-9)."""
        st = self._active_task_state() if conversation_id is None else self._state_for(conversation_id)
        with self._cond:  # 그 대화의 상태와 대기열만 건드린다(다른 대화는 그대로 일한다, 2F-54 PR 4)
            st.stop_requested = True
            st.stop_task = st.queue.running
            st.midrun_active = False
            dropped = st.queue.clear_waiting()
            dropped_midrun = [n.task for n in st.midrun]
            st.midrun.clear()
            self._cond.notify_all()
        dropped_all = [*dropped, *dropped_midrun]
        if dropped_all:
            text = f"대기 중이던 {len(dropped_all)}개를 취소했습니다."
            for channel in dict.fromkeys(t.channel for t in dropped_all):
                if channel != shown_to:
                    self.notify(text, channel)
        return len(dropped_all)

    def stop_channel(self, channel: str) -> None:
        """그 채널에서 시작한 작업만 멈추고 대기 중인 것도 버린다(채널 잠금). 다른 채널의 작업은 그대로다."""
        for st in self.task_states:
            with self._cond:
                st.queue.drop_channel(channel)
                st.midrun = [n for n in st.midrun if n.task.channel != channel]
                running = st.queue.running
                if running is not None and running.channel == channel:
                    st.stop_requested = True
                    st.stop_task = running
                    self._cond.notify_all()

    def reachable_channels(self) -> list[tuple[str, bool]]:
        """지금 알림을 받을 수 있는 채널 (이름, 원격인가). 오류 상태, 잠긴 채널, 보는 사람이 없는 웹은 뺀다(2B-4 예약 알림)."""
        out: list[tuple[str, bool]] = []
        for name, adapter in list(self._adapters.items()):
            if self.status.get(name) == "error" or getattr(adapter, "locked", False):
                continue
            viewer = getattr(adapter, "has_viewer", None)
            if callable(viewer) and not self._safe(name, viewer):
                continue
            out.append((name, self._remote.get(name, False)))
        return out

    def notify(self, text: str, channel: str | None = None, *, undo: str | None = None) -> None:
        """명령 결과 같은 안내를 요청한 채널에 보낸다(답이 아니라 알림). `undo`는 되돌리는 슬래시 한 줄(웹은 [되돌리기] 버튼)."""
        payload: dict[str, Any] = {"text": text, "persist": True}
        if undo:
            payload["undo"] = undo
        target = channel or self.origin
        running = self.queue.running  # 지난 작업의 출처만 남아 있을 때는 폰으로 보내지 않는다
        if channel is None and self._own_only(target) and not (self._serves(target) and running is not None):
            target = next((n for n in self._adapters if not self._own_only(n)), "")
        self._send(target, PROGRESS, payload)

    def _own_only(self, name: str) -> bool:
        """자기 대화의 것만 받는 채널(Telegram). 다른 채널이 시킨 작업의 진행·카드·안내는 보내지 않는다."""
        return bool(getattr(self._adapters.get(name), "own_only", False))

    def _serves(self, name: str) -> bool:
        """지금 일의 안내를 이 채널에 보낼 수 있는가. 예약 실행 중의 안내는 own_only 채널에 가지 않는다(카드는 present가 따로 정한다)."""
        return not self._own_only(name) or (not self.schedule_running and self.origin == name)

    # ---------------------------------------------------------------- 출력 (Sink)
    def deliver(self, response: Response) -> None:
        """출구 함수가 부른다. 비밀 가리기는 전체 텍스트에 한 번, 그 다음 채널 길이 한도로 나눈다."""
        channel = self.origin if self.origin in self._adapters else next(iter(self._adapters), "")
        entry = self.channels.get(channel)
        limit = entry.capabilities.max_message_chars if entry else None
        live = getattr(self._adapters.get(channel), "message_limit", None)
        if callable(live):  # A2 6.1: 텔레그램은 한 번에 보낼 양(설정 파일의 지금 값)으로 나눈다
            limit = live()
        parts = render_for_channel(response.text, limit)
        status = "\n".join(render_for_channel(response.status, None))
        for index, part in enumerate(parts, 1):
            self._send(channel, AGENT_RESPONSE, {
                "text": part, "part": index, "parts": len(parts), "outcome": response.outcome,
                "status": status if index == len(parts) else "",
                **({"files": [dict(f) for f in response.files]} if index == len(parts) else {}),
                **({"footer": response.footer} if index == len(parts) and response.footer else {}),
            })

    def broadcast(self, kind: str, payload: dict[str, Any]) -> None:
        for name in list(self._adapters):
            self._send(name, kind, payload)

    def _send(self, channel: str, kind: str, payload: dict[str, Any]) -> None:
        adapter = self._adapters.get(channel)
        if adapter is None:
            return
        if kind == PROGRESS and "conversation_id" not in payload:
            payload = {**payload, "conversation_id": self.conversation_fn()}  # 어느 대화의 진행인지(화면이 보는 대화만 보인다)
        if kind in (PROGRESS, AGENT_RESPONSE) and self._remote.get(channel) and isinstance(payload.get("text"), str):
            prefix = self.running_prefix()  # 일하는 대화가 둘 이상일 때만 어느 대화의 것인지 앞에 붙인다(2F-54 PR 4)
            if prefix:
                payload = {**payload, "text": prefix + payload["text"]}
        event = Event(kind, self.session_id, channel, payload=payload, ts=self._clock.time())
        self._safe(channel, lambda: adapter.send(event), sending=True)

    def _safe(self, channel: str, fn: Callable[[], Any], *, sending: bool = False) -> Any:
        """어댑터 호출. 실패하면 채널을 오류로 표시한다. 보내기 실패로 생긴 오류는 다음 보내기가 성공하면 되돌린다."""
        try:
            result = fn()
        except Exception as exc:  # 어댑터 오류는 커널을 멈추지 않는다
            self.errors.append((channel, type(exc).__name__))
            self.status[channel] = "error"
            if sending:
                self._send_failed.add(channel)
            else:  # 시작 실패 같은 오류는 보내기 성공으로 지우지 않는다
                self._send_failed.discard(channel)
            return None
        if sending and channel in self._send_failed:
            self._send_failed.discard(channel)
            if self.status.get(channel) == "error":
                self.status[channel] = "connected"
        return result

    # ---------------------------------------------------------------- 승인 수준 (U3)
    @property
    def approval_mode(self) -> str:
        """이 작업에 적용할 승인 모드. 텔레그램에서 시킨 작업은 컴퓨터에서 고른 모드를 따르지 않는다:
        기본은 고위험만 확인이고, 텔레그램에서 /승인 자동을 친 대화만 자동이다."""
        running = self.queue.running
        if running is None or not self._own_only(running.channel):
            return self.__dict__.get("_mode_value", modes_mod.DEFAULT_MODE)
        self._expire_phone_auto()
        if self._phone_auto and self._phone_auto == self.conversation_fn():
            return modes_mod.AUTO
        return modes_mod.DEFAULT_MODE

    @approval_mode.setter
    def approval_mode(self, value: str) -> None:
        self.__dict__["_mode_value"] = value

    # ------------------------------------------------------------ 텔레그램 자동 모드
    def phone_auto_on(self) -> bool:
        self._expire_phone_auto()
        return bool(self._phone_auto)

    def _expire_phone_auto(self) -> None:
        """켠 뒤 PHONE_AUTO_HOURS가 지났으면 끄고 텔레그램에 알린다."""
        if self._phone_auto and self._clock.time() >= self._phone_auto_until:
            self.stop_phone_auto(f"{PHONE_AUTO_HOURS}시간 지남")
            self.notify(f"자동 모드를 켠 지 {PHONE_AUTO_HOURS}시간이 지나 껐습니다. 이제 고위험만 확인입니다. "
                        "다시 켜려면 /승인 자동", "telegram")

    def phone_auto_gate(self) -> str:
        """텔레그램에서 자동 모드를 켜기 전에 암호를 물어도 되는가. 되면 빈 문자열, 아니면 사용자에게 보일 이유."""
        if not telegram_auto_password.has_password():
            return NO_PASSWORD_TEXT
        left = telegram_auto_password.blocked_left(self._clock.time())
        return blocked_text(left) if left > 0 else ""

    def stop_phone_auto(self, why: str) -> None:
        """텔레그램 밖의 일(잠금, 연결 끊김, 허용 사용자 변경, 컴퓨터의 끄기 버튼)로 끈다."""
        if not self._phone_auto:
            return
        self._phone_auto = ""
        self._record_mode("mode_change", f"텔레그램 자동 모드 끔({why})")
        self.notify(f"텔레그램 자동 모드가 꺼졌습니다({why}).", "web")

    def set_phone_auto(self, on: bool, password: str | None = None) -> str:
        """텔레그램에서 직접 친 /승인 자동. 텔레그램 대화에 묶인 스레드가 부른다. 답할 문구를 돌려준다.

        켜기는 여기서 암호를 직접 확인한다(어댑터가 확인한 결과를 넘기는 길은 없다). 끄기는 암호가 필요 없다."""
        if not on:
            if not self._phone_auto:
                return "텔레그램 자동 모드는 켜져 있지 않습니다."
            self._phone_auto, self._phone_auto_until = "", 0.0
            self._record_mode("mode_change", "텔레그램 자동 모드 끔 | 채널: telegram")
            self.notify("텔레그램 대화의 자동 모드가 꺼졌습니다.", "web")
            return "자동 모드를 껐습니다. 이제 고위험만 확인입니다."
        now = self._clock.time()
        was_blocked = telegram_auto_password.blocked_left(now) > 0
        result = telegram_auto_password.check(password, now)
        if result == telegram_auto_password.NO_PASSWORD:
            return NO_PASSWORD_TEXT
        if result == telegram_auto_password.EMPTY:
            return "암호를 입력하세요."
        if result == telegram_auto_password.BLOCKED:
            if not was_blocked:  # 방금 연속으로 틀려 차단이 시작됐다
                self._record_mode("mode_refused", "텔레그램 자동 모드 켜기 차단: 암호 연속 틀림 | 채널: telegram")
                self.notify("텔레그램에서 자동 모드 암호를 연속으로 틀려 켜기를 막았습니다.", "web")
            return blocked_text(telegram_auto_password.blocked_left(now))
        if result == telegram_auto_password.LOCK:
            if self._lock_telegram():
                return "암호를 계속 틀려 텔레그램을 잠갔습니다. 푸는 것은 이 컴퓨터에서만 됩니다(ohbuba telegram unlock)."
            telegram_auto_password.block_now(now)  # 못 잠갔으니 추측 기회를 새로 주지 않고 차단 시간을 건다
            return (f"잠그지 못했습니다. {telegram_auto_password.BLOCK_SEC // 60}분 동안 암호 입력을 막았습니다. "
                    "컴퓨터에서 확인하세요.")
        if result == telegram_auto_password.WRONG:
            self._record_mode("mode_refused", "텔레그램 자동 모드 켜기 거절: 암호가 맞지 않음 | 채널: telegram")
            return "암호가 맞지 않습니다."
        self._phone_auto = self.conversation_fn()
        self._phone_auto_until = now + PHONE_AUTO_HOURS * 3600
        self._record_mode("mode_change", "텔레그램 자동 모드 켬 | 채널: telegram")
        self.notify("텔레그램 대화의 자동 모드가 켜졌습니다. 끄려면 [텔레그램 자동 모드 끄기]를 누르세요.", "web")
        return ("이 텔레그램 대화를 자동 모드로 바꿨습니다. 승인 카드 없이 삭제·전송도 실행합니다. "
                "텔레그램 계정을 가진 사람도 같은 일을 시킬 수 있습니다. 설정·승인·예산·보안 변경은 여전히 거부합니다. "
                f"{PHONE_AUTO_HOURS}시간이 지나거나 새 대화를 시작하거나 다시 시작하면 꺼집니다. 끄기: /승인 자동 끄기")

    def _lock_telegram(self) -> bool:
        """암호를 연이어 틀려 채널을 잠근다(풀기는 기존대로 컴퓨터에서만). 잠갔으면 True, 못 잠갔으면 False."""
        from ohbuba import telegram_lock

        self.stop_phone_auto("암호를 연속으로 틀림")
        try:
            telegram_lock.lock()
        except Exception:  # noqa: BLE001  잠금을 못 써도 숨기지 않는다: 알리고 입력을 막는다
            self._record_mode("mode_refused", "텔레그램 잠금 실패: 자동 모드 암호 차단 반복 | 채널: telegram")
            self.notify("텔레그램에서 자동 모드 암호를 계속 틀렸지만 텔레그램을 잠그지 못했습니다. "
                        f"암호 입력을 {telegram_auto_password.BLOCK_SEC // 60}분 막았습니다. 컴퓨터에서 확인하세요.", "web")
            return False
        self._record_mode("mode_refused", "텔레그램 잠금: 자동 모드 암호 차단 반복 | 채널: telegram")
        self.notify("텔레그램에서 자동 모드 암호를 계속 틀려 텔레그램을 잠갔습니다. 푸는 것은 이 컴퓨터에서만 됩니다.", "web")
        for adapter in list(self._adapters.values()):
            refresh = getattr(adapter, "refresh_lock", None)
            if callable(refresh):
                refresh()
        return True

    def _record_mode(self, kind: str, detail: str) -> None:
        """승인 모드의 바뀜·거절을 감사 기록에 한 줄 남긴다(2F-35). 못 남겨도 모드 바꾸기는 막지 않는다."""
        recorder = self.mode_recorder
        if recorder is None:
            return
        try:
            recorder(kind, detail)
        except Exception:  # noqa: BLE001
            try:  # 기록 실패는 한 줄로 알리되(모드 변경은 이미 끝났고 막지 않는다) 알림이 실패해도 조용히 넘어간다
                self.notify("승인 모드가 바뀐 기록을 감사 기록에 남기지 못했습니다. 모드 변경은 그대로 적용됐습니다.")
            except Exception:  # noqa: BLE001
                pass

    def _record_change(self, before: str, after: str, via: str) -> None:
        if before != after:  # 상태가 안 바뀐 재확인은 남기지 않는다
            self._record_mode("mode_change", f"{before} -> {after} | 채널: {via or self.origin}")

    def bind_mode_audit(self, audit: Any) -> None:
        """감사 기록을 연결하고 시작 모드를 한 줄 남긴다(CLI·웹 실행이 감사 기록을 만든 직후에 한 번)."""
        self.mode_recorder = lambda kind, detail: audit.write(kind, tool="mode", ok=kind != "mode_refused", detail=detail)
        self.record_start_mode()

    def record_start_mode(self) -> None:
        """실행을 시작하며 정해진 승인 모드를 한 줄 남긴다(재시작으로 자동이 풀린 것이 기록에서 보이게)."""
        self._record_mode("mode_change", f"(시작) -> {self.approval_mode} | 채널: start")

    def set_approval_mode(self, mode: str, *, save_default: bool = False, via: str = "") -> str:
        """이 세션의 승인 모드를 바꾼다(메모리에만 둔다). 자동 모드는 켜는 쪽(경고 화면)에서만 부르고 기본값으로 저장하지 않는다."""
        if mode not in MODES:
            raise ValueError(mode)
        if mode == modes_mod.AUTO:  # 자동 모드는 enable_auto_mode(경고 확인)로만 켠다
            raise ValueError("자동 모드는 경고 화면을 거쳐 켭니다")
        before = self.approval_mode
        self.approval_mode = mode
        self._record_change(before, mode, via)
        if save_default:
            self.approval_default = mode
        self.notify(f"승인 방식을 '{MODE_LABELS[mode]}'(으)로 바꿨습니다." + (" 기본값으로도 저장했습니다." if save_default else " 이 세션에서만 적용됩니다."))
        return mode

    @property
    def AUTO_WARNING(self) -> str:  # noqa: N802
        """자동 모드 경고. 한도 숫자는 지금 설정값에서 읽는다."""
        if self.config_fn is None:
            limits = "하루 예산과 작업 시간 한도는 설정한 값 그대로입니다."
        else:
            config = self.config_fn()
            limits = f"하루 ${config.daily_usd:g}·작업 {config.run_time_limit_min:g}분 한도는 그대로입니다."
        return ("자동 모드를 켜면 승인 카드가 하나도 뜨지 않습니다. 삭제, 외부 전송, 시스템 명령, 설치, 외부 글이 시킨 실행, "
                "비밀 파일에서 읽은 값이 실린 명령도 묻지 않고 알림만 하고 실행합니다. "
                f"설정·승인·보안 변경처럼 확인이 꼭 필요한 일은 하지 않고, 한도를 늘려야 할 때는 묻지 않고 멈춥니다. {limits} "
                "이 세션에서만 켜지고 다시 시작하면 꺼집니다.")

    def enable_auto_mode(self, *, local: bool, confirmed: bool, via: str = "", record_refusal: bool = True) -> str | None:
        """자동 모드를 켠다. 이 컴퓨터(CLI·로컬 웹)에서 경고 화면을 확인한 뒤에만 켜진다. 거절 이유 문구를 돌려주고, 켜졌으면 None.

        모델·Telegram·원격 웹·예약 실행은 이 길을 쓸 수 없다. 기본값으로 저장하지 않는다(세션에서만).
        거절은 원인만 감사 기록에 남긴다(`record_refusal=False`: 경고 화면을 보여 주려고 일부러 부른 첫 단계)."""
        if not local:
            if record_refusal:
                self._record_mode("mode_refused", f"자동 모드 켜기 거절: 이 컴퓨터가 아님 | 채널: {via or self.origin}")
            return "자동 모드는 이 컴퓨터(CLI나 이 컴퓨터의 웹 화면)에서만 켤 수 있습니다."
        if not confirmed:
            if record_refusal:
                self._record_mode("mode_refused", f"자동 모드 켜기 거절: 경고를 확인하지 않음 | 채널: {via or self.origin}")
            return "경고를 확인해야 켤 수 있습니다. " + self.AUTO_WARNING
        before = self.approval_mode
        self.approval_mode = modes_mod.AUTO
        self._record_change(before, modes_mod.AUTO, via)
        self.auto_since = self._clock.now() if hasattr(self._clock, "now") else 0.0
        self.notify("자동 모드를 켰습니다. 이 세션에서만 적용되고, 끄려면 '자동 모드' 표시를 누르거나 /승인 자동 끄기를 입력하세요.")
        if self.local_conversations_fn() >= 2:  # 승인 모드는 대화가 함께 쓴다(알리기만 한다)
            self.notify("다른 대화도 자동이 됩니다.")
        return None

    def disable_auto_mode(self, *, via: str = "") -> None:
        if self.approval_mode == modes_mod.AUTO:
            self.approval_mode = self.approval_default if self.approval_default != modes_mod.AUTO else modes_mod.DEFAULT_MODE
            self._record_change(modes_mod.AUTO, self.approval_mode, via)
            self.notify(f"자동 모드를 껐습니다. 승인 방식: {MODE_LABELS[self.approval_mode]}.")

    SCOPE_PRESETS = ("", "read", "edit", "edit_test")

    def set_scope_preset(self, preset: str, test_command: str = "") -> str | None:
        """작업 범위 프리셋(2-C A-9): 사용자가 이 컴퓨터에서 고른다. 모델의 계획 문장·한도 검토로는 넓어지지 않는다. 메모리에만 둔다.
        잘못된 값이면 안내 문구를 돌려준다."""
        if preset not in self.SCOPE_PRESETS:
            return "작업 범위는 읽기만, 이 폴더 수정까지, 수정과 테스트까지 중 하나입니다."
        if preset == "edit_test" and (not test_command.strip() or len(test_command) > 300):
            return "수정과 테스트까지를 고르려면 허용할 테스트·빌드 명령 하나를 적어 주세요."
        self.scope_preset = preset
        self.scope_test_command = test_command.strip() if preset == "edit_test" else ""
        label = {"": "해제", "read": "읽기만", "edit": "이 폴더 수정까지", "edit_test": "수정과 테스트까지"}[preset]
        self.notify(f"작업 범위: {label}" + (f" (허용 명령: {self.scope_test_command})" if self.scope_test_command else ""))
        return None

    def note_choice(self, card_id: str, *, remember: str = "", excluded: list[int] | None = None, local: bool = True,
                    allow_remote_rules: bool = False, checks: list[str] | None = None, text: str = "") -> None:
        """사용자가 카드에서 규칙 버튼을 눌렀거나 묶음 항목을 뺐다. 승인 답이 오기 전에 기록한다. 원격 채널은 규칙을 만들 수 없다.

        `checks`는 도구 검토 카드의 확인 상자(read: 읽기 선언 확인) 또는 계획 단위 승인의 명령군. 이 컴퓨터에서만 받는다."""
        entry: dict[str, Any] = {}
        if checks and local:
            entry["checks"] = sorted({c for c in checks if c in ("read", "read_queries", "build_test", "workspace_scripts")
                                      or str(c).startswith("quiet:")})  # quiet: 외부 앱 도구 검토의 "묻지 않음"
        if remember in ("session", "folder", "global") and (local or allow_remote_rules):
            entry["remember"] = remember
        if excluded:
            entry["excluded"] = [i for i in excluded if isinstance(i, int)][:200]
        if text and local:  # 노하우 카드에서 고친 글(이 컴퓨터에서만)
            entry["text"] = text[:500]
        if entry:
            self._choices[card_id] = entry

    def take_choice(self, card_id: str) -> dict[str, Any] | None:
        return self._choices.pop(card_id, None)

    def _auto_allowed(self, card: Card) -> str | None:
        """카드 없이 진행해도 되면 이유 문구, 아니면 None.

        보호 항목(설정·승인·인증·보안)은 어떤 수준에서도, "같은 종류 허용"으로도 넘기지 않는다(Rev 2.2)."""
        if getattr(card, "decided", False):
            return None  # 게이트가 승인 모드와 요청 출처를 이미 적용해 띄운 카드: 여기서 다시 걸러 내지 않는다
        if getattr(card, "spends", False):
            return None  # 비용이 늘어나는 확인은 사람에게 묻는다(자동 모드는 늘리지 않고 멈춘다)
        tier = getattr(card, "tier", "")
        if tier in ("read", "medium"):  # 경고 이유가 붙은 읽기·중위험 카드: 확인 없이 진행한다
            if getattr(card, "protected", False):
                return None
            return "읽기 작업" if tier == "read" else "되돌릴 수 있는 작업"
        mode = self.approval_mode
        st = self._active_task_state()
        if mode == modes_mod.HIGH_ONLY and (st.mixed_remote_web or (self._remote.get(self.origin) and not self._own_only(self.origin))):
            mode = modes_mod.MEDIUM_UP  # 원격에서 시킨 작업(또는 섞인 경우)은 게이트와 같이 카드를 띄운다
        level = modes_mod.legacy_level(mode)  # 게이트를 거치지 않는 확인 카드(기억 확인, 한도 확인 등)
        if level == "always" or getattr(card, "protected", False):
            return None
        if getattr(card, "nongit", False):  # 비git 폴더의 편집·덮어쓰기는 모두 허용·같은 종류 허용에서도 카드(Rev 2.5 X1-5)
            return None
        kind = classify_card(card)
        if level == "few":
            if kind not in FEW_AUTO:
                return None
            return "읽기 작업" if kind == Scope.READ.value else "되돌릴 수 있는 작업"
        if level == "all":
            if self._remote_high(card):
                return None  # 원격에서 온 고위험은 기존 규칙대로 카드(원격 승인 불가)
            return "모두 허용(경고만)"
        return None

    def _remote_high(self, card: Card) -> bool:
        if self._active_task_state().mixed_remote_web:
            return True  # 원격 웹 등 다른 원격 채널이 섞였으면 더 엄격한 규칙(항상 카드)
        origin = self.origin
        remote = self._remote.get(origin, False)
        if not remote:
            return False
        risk = risk_of(getattr(card, "risk", None))
        if risk is Risk.LOCAL:
            return True
        if self._own_only(origin):  # 텔레그램은 승인 모드를 컴퓨터와 같은 규칙으로 적용한다
            return False
        return risk is Risk.HIGH and not self.policy.decide(risk, "low", user_tool=bool(getattr(card, "user_tool", False)))[0]

    # ---------------------------------------------------------------- 대화창에 보이는 진행 안내(Rev 2.13)
    def ack_event(self, text: str) -> None:
        """작업을 시작하기 전에 모델이 한 문장으로 말한 이해한 내용. 요청이 온 채널의 대화창에 보인다."""
        line = redact(text).strip()[:300]
        if line.rstrip(".") == START_LINE and any(s["text"] == START_LINE for s in self.progress_steps[:1]):
            return  # 작업 시작 때 같은 줄을 이미 보였다
        self._send(self.origin, PROGRESS, {"text": line, "persist": True, "ack": True})

    def work_event(self, text: str) -> None:
        """주요 진행 한 줄(파일 수정, 명령 실행 등). 웹 대화창에만 보이고 같은 줄을 연달아 보내지 않는다."""
        text = redact(text).strip()[:120]
        if not text or text == self._last_work:
            return
        self._last_work = text
        self._send("web", PROGRESS, {"text": text, "persist": True, "work": True})

    def verify_state(self, run_id: int, line: str, reinforce: bool, channel: str | None) -> None:
        """답을 보낸 뒤의 검토 결과(설계서 6단계). 웹은 그 답 아래를 고치고, 다른 채널은 지적이 있을 때만 한 줄 보낸다."""
        update = getattr(self._adapters.get(channel or ""), "update_verify", None)
        if callable(update):
            update(run_id, [x for x in line.split("\n") if x], reinforce)
        elif line:
            self.notify(line, channel)

    def notice_card(self, card: dict[str, Any]) -> None:
        """알림 카드([무관함]·[실제 문제였음])는 웹 화면에만 보낸다(하네스 묶음 3)."""
        self._send("web", PROGRESS, {"text": card["text"], "notice_card": card})

    # ---------------------------------------------------------------- 진행 상황 (U6)
    def progress_event(self, kind: str, text: str) -> None:
        now = self._clock.monotonic()
        if kind == "start":
            self.progress_steps = []
            self.progress_started = now
        started = self.progress_started if self.progress_started is not None else now
        step = {"kind": kind, "text": redact(text)[:120], "n": len(self.progress_steps) + (0 if kind in ("done", "stopped") else 1),
                "elapsed": round(now - started, 1), "at": now, "conversation_id": self.conversation_fn(),
                "channel": self._origin}  # 어느 채널이 시킨 작업의 단계인가
        if kind not in ("done", "stopped"):
            self.progress_steps.append(step)
        for fn in list(self.progress_listeners):
            try:
                fn(step, list(self.progress_steps))
            except Exception as exc:  # 화면 하나의 오류가 다른 화면과 작업을 막지 않는다. 원인은 운영 로그에 남긴다
                self._log(f"진행 표시 전달 실패: {type(exc).__name__}: {exc}")

    # ---------------------------------------------------------------- 승인 (Approver)
    def ask(self, card: Card) -> bool:
        self.last_choice = ""
        self.last_reason = ""
        self.last_outcome = ""  # 이번 카드의 결과: approved / denied / expired (승인 기록이 읽는다)
        self.last_skip = self.last_card_id = self.last_channel = ""
        self.last_local = False
        why = self._auto_allowed(card)
        if why is not None:
            kind = classify_card(card)
            mark = "⚠ 되돌릴 수 없는 작업 실행: " if kind == Scope.IRREVERSIBLE.value else "확인 없이 진행: "
            self.progress_event("auto", mark + card.title)
            return True
        if self.approval_mode == modes_mod.AUTO:  # 자동 모드는 카드를 띄우지 않는다: 여기까지 온 확인은 하지 않고 남겨 둔다
            self.last_outcome = "expired"  # 거절이 아니다(검토 대기 초안은 남는다)
            self.last_skip = "auto"
            if not card.spends:  # 비용이 늘어나는 확인은 멈춤 안내가 이유와 이어 가는 방법을 함께 말한다
                self.notify(f"자동 모드라 확인 카드를 띄우지 않고 하지 않았습니다: {card.title}. 승인 방식을 바꾼 뒤 다시 하세요.")
            return False
        self.progress_event("approval", "승인을 기다리는 중")
        wait = self._task_wait
        wait.count += max(1, len(getattr(card, "items", None) or []))  # 묶음 카드는 항목 수만큼 센다(2-C)
        if wait.count > self.policy.max_approvals_per_task:
            self.limit_info = ("approvals.max_approvals_per_task", wait.count, self.policy.max_approvals_per_task, "count")
            self.last_skip = "limit"
            self.limit_reached = f"승인 요청이 한 작업에 {self.policy.max_approvals_per_task}건을 넘었습니다. 카드를 묶어 요청하거나 설정 approvals.max_approvals_per_task로 상한을 올릴 수 있습니다."
            return False
        if wait.seconds >= self._max_wait_sec:
            self.limit_info = ("approvals.max_total_wait_min", wait.seconds / 60, self._max_wait_sec / 60, "min")
            self.limit_reached = f"승인 대기 시간 합계가 {self._max_wait_sec / 60:g}분을 넘었습니다."
            self.last_skip = "limit"
            return False
        state = self.present(card, wait)
        self.last_outcome = state
        warn_at = self.policy.warn_wait_min * 60
        if 0 < warn_at <= wait.seconds < self._max_wait_sec and not wait.warned:
            wait.warned = True
            self.notify(f"승인 대기 합계가 {wait.seconds / 60:.0f}분입니다(승인 요청 {wait.count}건). "
                        f"{self._max_wait_sec / 60:g}분이 되면 작업이 멈춥니다. 대기 중인 카드를 승인하거나 거절해 주세요.")
        if wait.seconds >= self._max_wait_sec:
            self.limit_info = ("approvals.max_total_wait_min", wait.seconds / 60, self._max_wait_sec / 60, "min")
            self.limit_reached = f"승인 대기 시간 합계가 {self._max_wait_sec / 60:g}분을 넘었습니다."
        return state == "approved"

    def notice(self, text: str, *, delay_sec: float = 0.0, irreversible: bool = False) -> bool:
        """알림 후 진행(2-C A-5): 알림을 채널에 보이고 바로 진행한다. 취소 대기(0~10초) 동안 [중지]를 누르면 False."""
        head = text.splitlines()[0][:110]
        self.progress_event("auto", ("⚠ 되돌릴 수 없는 작업 실행: " + head) if irreversible else head)
        self.notify(text)
        if delay_sec > 0:
            deadline = self._clock.monotonic() + min(10.0, float(delay_sec))
            with self._cond:
                while self._clock.monotonic() < deadline and not self.stop_requested:
                    self._cond.wait(POLL_SEC)
        return not self.stop_requested

    def _takes_schedule_cards(self, name: str) -> bool:
        fn = getattr(self._adapters.get(name), "schedule_cards", None)
        return bool(fn and fn())

    def present(self, card: Card, wait: TaskWait, *, deadline_sec: float | None = None, schedule: str = "") -> str:
        """카드를 연결된 채널에 띄우고 답을 기다린다. 승인 수준은 보지 않는다(부르는 쪽이 정한다).

        돌려주는 값: approved / denied / expired. deadline_sec가 있으면 그 시간이 지나면 만료로 본다(예약 실행의
        총 대기 상한). 기다린 시간은 wait와 waited_sec에 더한다. schedule은 예약 실행의 카드일 때 그 작업 이름."""
        risk = risk_of(getattr(card, "risk", None))
        if schedule:  # 예약 카드: 폰에는 설정이 켜져 있을 때만. 설정·보안 변경 성격은 이 컴퓨터에서만 승인
            if getattr(card, "protected", False) or getattr(card, "scope", "") == Scope.CONFIG.value:
                risk = Risk.LOCAL
            names = tuple(n for n in self._adapters if not self._own_only(n) or self._takes_schedule_cards(n))
        else:  # 폰에는 폰에서 시킨 작업(또는 중간 말이 섞인 작업)의 카드만
            st_cards = self._active_task_state()
            names = tuple(n for n in self._adapters if not self._own_only(n) or self.origin == n or n in st_cards.mixed_channels)
        user_tool = bool(getattr(card, "user_tool", False))
        origin = None if schedule else self.origin  # 예약 카드는 시킨 채널이 없다(재알림도 보내지 않는다)
        record = self.broker.create(card.tool, card.action_hash, risk, names, origin=origin, user_tool=user_tool)
        started = self._clock.monotonic()
        st = self._active_task_state()  # 이 카드를 띄운 대화의 상태(중지는 그 대화의 것만 본다)
        conv_id = self.conversation_fn()
        label = self.conversation_label(conv_id)
        # 비동기 채널에 먼저 띄우고, 그 자리에서 답을 읽는 채널(CLI)은 마지막에 띄운다.
        ordered = sorted(names, key=lambda n: self.channels.get(n).capabilities.blocking_approval)
        for name in ordered:
            adapter = self._adapters[name]
            can, chars, why = self.policy.decide(risk, self.trust_of(name), user_tool=user_tool, phone=self._own_only(name))
            view = ApprovalView(record.card_id, card, risk.value, can, why, chars, card.action_hash[:8],
                                record.expires, conversation_label=label, conversation_id=conv_id, schedule=schedule)
            reply = self._safe(name, lambda a=adapter, v=view: a.present_approval(v))
            if isinstance(reply, ApprovalReply):
                self.respond(name, reply)
            if record.state is not CardState.PENDING:
                break
        reminds, next_remind = 0, self.policy.remind_after_min * 60
        remote_origin = bool(record.origin and self._remote.get(record.origin))
        alert_after, alerted = self.policy.alert_after_sec, False
        with self._cond:
            while record.state is CardState.PENDING:
                if remote_origin and 0 < next_remind <= self._clock.monotonic() - started and reminds < self.policy.max_reminds:
                    reminds += 1
                    next_remind += self.policy.remind_after_min * 60
                    self._send(record.origin, PROGRESS, {"text": remind_text(card, reminds, self._clock.monotonic() - started,
                                                                              record.expires - self._clock.time()), "persist": True})
                if st.stop_requested:
                    record.state, record.used = CardState.DENIED, True
                    break
                if self.broker.expire_due():
                    break
                if deadline_sec is not None and self._clock.monotonic() - started >= deadline_sec:
                    record.state, record.used = CardState.EXPIRED, True
                    break
                if not alerted and 0 < alert_after <= self._clock.monotonic() - started:
                    alerted = True  # 보내기가 느려도 승인 응답을 막지 않게 따로 보낸다
                    threading.Thread(target=self._alert_card, args=(record,), daemon=True).start()
                self._cond.wait(POLL_SEC)
        spent = self._clock.monotonic() - started
        wait.seconds += spent
        self.waited_sec += spent
        if record.state is CardState.EXPIRED:
            self.last_outcome, self.last_card_id, self.last_channel = "expired", record.card_id, ""
            self._close_others(record, "expired", except_channel=None)
            targets = [record.origin if record.origin in self._adapters else next(iter(self._adapters), "")]
            text = EXPIRED_TEXT
            if schedule:  # 카드를 받은 폰에도 만료를 알린다
                targets, text = list(names), f"[예약: {schedule}] {EXPIRED_TEXT}"
            for target in targets:
                self._send(target, ERROR, {"code": "approval_expired", "text": text})
            return "expired"
        self.last_choice = record.choice if record.state is CardState.DENIED else ""  # 거절과 함께 고른 다른 선택지
        self.last_reason = record.reason if record.state is CardState.DENIED else ""  # 거절하며 적은 이유(데이터)
        self.last_card_id, self.last_channel = record.card_id, record.resolved_by or ""
        self.last_local = record.card_id in self.__dict__.get("_local_cards", set())
        approved = record.state is CardState.APPROVED
        if approved and card.action_hash:  # 실행 직전 해시 대조
            approved = self.broker.verify_before_run(record.card_id, action_hash(card.tool, card.args))
        return "approved" if approved else "denied"

    def _alert_card(self, record) -> None:
        """답 없는 카드를 한 번 알린다(카드 상태·만료는 바꾸지 않는다). 카드를 띄운 화면에는 알림 표시를, 카드를 받지 않은
        폰 채널에는 짧은 글만 보낸다(카드를 받은 폰은 이미 알고 있고, 재알림도 따로 있다)."""
        for name, adapter in list(self._adapters.items()):
            if record.state is not CardState.PENDING:
                return
            alert = getattr(adapter, "alert_approval", None)
            if name in record.channels and callable(alert):
                self._safe(name, lambda f=alert: f(record.card_id))
            elif name not in record.channels and self._own_only(name):
                # 대화 제목 머리표(running_prefix)가 붙지 않게 _send를 거치지 않는다
                event = Event(PROGRESS, self.session_id, name, ts=self._clock.time(),
                              payload={"text": alert_text(record.expires - self._clock.time()), "persist": True})
                self._safe(name, lambda a=adapter, e=event: a.send(e), sending=True)

    def pending_approval_count(self) -> int:
        """현재 응답을 기다리는 승인 카드 건수."""
        with self._cond:
            pending = getattr(self.broker, "pending", None)
            if callable(pending):
                return len(pending())
            records = getattr(self.broker, "_records", {})
            return sum(1 for r in records.values() if getattr(r, "state", "") == "pending")

    def longest_pending_wait_sec(self) -> float:
        """현재 응답 없는 승인 카드 중 가장 오래 기다린 시간(초)."""
        with self._cond:
            now = self._clock.time()
            records = getattr(self.broker, "_records", {})
            waits = [max(0.0, now - float(getattr(r, "created", now)))
                     for r in records.values() if getattr(r, "state", "") == "pending"]
            return max(waits, default=0.0)

    def can_reach(self, risk: str | None) -> bool:
        """지금 이 위험 수준의 카드를 승인할 수 있는 채널이 열려 있는가(예약 실행의 wait가 쓴다).

        보는 사람이 있는지 알려 주는 어댑터(웹: 열린 브라우저)는 그 값을 따른다. 고위험 카드를 어느 채널이 승인할 수
        있는지는 승인 정책이 정한다(텔레그램은 approve_high_risk_telegram)."""
        level = risk_of(risk)
        for name, adapter in list(self._adapters.items()):
            viewer = getattr(adapter, "has_viewer", None)
            if callable(viewer) and not self._safe(name, viewer):
                continue
            if self.status.get(name) == "error" or (self._own_only(name) and (
                    getattr(adapter, "locked", False) or not self._takes_schedule_cards(name))):
                continue
            can, _, _ = self.policy.decide(level, self.trust_of(name), phone=self._own_only(name))
            if can:
                return True
        return False

    def respond(self, channel: str, reply: ApprovalReply, *, claimed_trust: str | None = None) -> Reply:
        allowed = self._allowed.get(channel)
        user_ok = allowed is None or (reply.user_id is not None and reply.user_id in allowed)
        with self._cond:
            sent = self.broker.get(reply.card_id)
            if sent is not None and self._own_only(channel) and channel not in sent.channels:  # 보낸 적 없는 카드는 답할 수 없다
                return Reply("unknown", "알 수 없는 카드입니다.")
            result = self.broker.respond(reply.card_id, reply.approved, channel=channel,
                                         trust=self.trust_of(channel, claimed_trust), user_allowed=user_ok,
                                         confirm=reply.confirm, choice=reply.choice, reason=reply.reason,
                                         phone=self._own_only(channel))
            record = self.broker.get(reply.card_id)
            if result.ok and record is not None:
                if self.trust_of(channel, claimed_trust) == "high":  # 터미널, 이 컴퓨터의 웹(원격 웹·메신저는 아니다)
                    self.__dict__.setdefault("_local_cards", set()).add(reply.card_id)
                self._close_others(record, result.result, except_channel=channel)
            self._cond.notify_all()
        return result

    def _close_others(self, record, outcome: str, *, except_channel: str | None) -> None:
        for name in record.channels:
            if name != except_channel and name in self._adapters:
                self._safe(name, lambda a=self._adapters[name]: a.close_approval(record.card_id, outcome))
