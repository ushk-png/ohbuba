"""작업 큐: 한 번에 한 작업, 대기열 최대 3(설정), 채널이 달라도 같은 큐."""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class QueuedTask:
    channel: str
    user_id: str | None
    text: str
    attachments: tuple = ()


class TaskQueue:
    RUN = "run"  # 바로 시작해도 됨
    QUEUED = "queued"
    BUSY = "busy"  # 대기열이 가득 참: "작업 중"으로 답하고 받지 않는다

    def __init__(self, max_waiting: int = 3) -> None:
        self.max_waiting = max_waiting
        self._lock = threading.Lock()
        self._waiting: deque[QueuedTask] = deque()
        self.running: QueuedTask | None = None

    def submit(self, task: QueuedTask) -> str:
        with self._lock:
            if self.running is None and not self._waiting:
                self.running = task
                return self.RUN
            if len(self._waiting) >= self.max_waiting:
                return self.BUSY
            self._waiting.append(task)
            return self.QUEUED

    def finish(self) -> QueuedTask | None:
        """실행 중이던 작업을 끝내고, 다음 작업이 있으면 실행 중으로 올려 돌려준다."""
        with self._lock:
            self.running = self._waiting.popleft() if self._waiting else None
            return self.running

    def clear_waiting(self) -> list[QueuedTask]:
        """대기 중인 작업을 모두 꺼내 버린다(/중지). 실행 중인 작업은 그대로 둔다. 버린 작업을 돌려준다."""
        with self._lock:
            dropped = list(self._waiting)
            self._waiting.clear()
            return dropped

    def waiting(self) -> int:
        return len(self._waiting)
