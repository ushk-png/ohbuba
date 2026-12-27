"""작업 큐: 대화마다 하나(2F-54 PR 3), 한 대화에서는 한 번에 한 작업, 대기열 최대 3(설정), 채널이 달라도 같은 큐.

여러 대화가 함께 일해도 되는 수는 `RunSlots`(동시 실행 자리)가 정한다. 자리가 없으면 새 작업은 거절하지 않고 그 대화의 대기열에
들어가 자리가 날 때까지 기다린다."""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass

# 동시에 일할 수 있는 대화 수의 코드상 상한. 설정(limits.max_concurrent_conversations)은 기본 1이고 2까지 받는다(2F-54 PR 8b)
ENABLED_MAX_CONCURRENT = 2


class RunSlots:
    """동시 실행 자리: 대화들의 큐가 같이 쓴다. 자리가 있으면 바로 시작하고, 없으면 기다린다."""

    def __init__(self, cap: int = 1) -> None:
        self.cap = max(1, min(int(cap), ENABLED_MAX_CONCURRENT))
        self._lock = threading.Lock()
        self.active = 0

    def try_acquire(self) -> bool:
        with self._lock:
            if self.active >= self.cap:
                return False
            self.active += 1
            return True

    def release(self) -> None:
        with self._lock:
            self.active = max(0, self.active - 1)


@dataclass(frozen=True)
class QueuedTask:
    channel: str
    user_id: str | None
    text: str
    attachments: tuple = ()
    when: str = "now"


@dataclass(frozen=True)
class MidrunNote:
    """작업 중에 온 사용자 말 하나. 번호와 변경 개수는 코드가 도착 순서대로 붙인다(실행 중 메모리에만 둔다)."""

    seq: int
    task: QueuedTask
    changed_count: int = 0


class TaskQueue:
    RUN = "run"  # 바로 시작해도 됨
    QUEUED = "queued"
    BUSY = "busy"  # 대기열이 가득 참: "작업 중"으로 답하고 받지 않는다

    def __init__(self, max_waiting: int = 3, slots: RunSlots | None = None) -> None:
        self.max_waiting = max_waiting
        self.slots = slots  # 없으면 이 큐만 쓴다(이전과 같다)
        self._lock = threading.Lock()
        self._waiting: deque[QueuedTask] = deque()
        self.running: QueuedTask | None = None

    def submit(self, task: QueuedTask) -> str:
        with self._lock:
            if self.running is None and not self._waiting and self._take_slot():
                self.running = task
                return self.RUN
            if len(self._waiting) >= self.max_waiting:
                return self.BUSY
            self._waiting.append(task)
            return self.QUEUED

    def finish(self) -> QueuedTask | None:
        """실행 중이던 작업을 끝내고, 다음 작업이 있으면 실행 중으로 올려 돌려준다."""
        with self._lock:
            if self.running is not None and self.slots is not None:
                self.slots.release()
            self.running = None
            return self._promote()

    def start_next(self) -> QueuedTask | None:
        """쉬는 중인 큐에서 자리가 났으면 기다리던 첫 작업을 실행 중으로 올려 돌려준다(없으면 None)."""
        with self._lock:
            return self._promote() if self.running is None else None

    def _take_slot(self) -> bool:
        return self.slots is None or self.slots.try_acquire()

    def _promote(self) -> QueuedTask | None:
        if self._waiting and self._take_slot():
            self.running = self._waiting.popleft()
        return self.running

    @property
    def waiting_for_other(self) -> bool:
        """일하고 있지 않은데 기다리는 작업이 있다 = 다른 대화가 자리를 쓰고 있다."""
        return self.running is None and bool(self._waiting)

    def clear_waiting(self) -> list[QueuedTask]:
        """대기 중인 작업을 모두 꺼내 버린다(/중지). 실행 중인 작업은 그대로 둔다. 버린 작업을 돌려준다."""
        with self._lock:
            dropped = list(self._waiting)
            self._waiting.clear()
            return dropped

    def drop_channel(self, channel: str) -> None:
        with self._lock:
            self._waiting = deque(t for t in self._waiting if t.channel != channel)

    def prepend_waiting(self, tasks: list[QueuedTask]) -> None:
        """전달하지 못한 중간 말을 상한(max_waiting)과 상관없이 다음 작업 맨 앞에 둔다."""
        if not tasks:
            return
        with self._lock:
            for task in reversed(tasks):
                self._waiting.appendleft(task)

    def waiting(self) -> int:
        return len(self._waiting)
