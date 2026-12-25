"""대화마다 작업 스레드 하나(2F-54 PR 8b). 상한 2에서만 쓴다(상한 1은 이전의 한 스레드 방식 그대로).

대화별 대기열에서 '실행 중'으로 올라온 작업마다, 그 대화의 컨텍스트와 작업 상태에 함께 묶은(`bind_conversation`) 스레드가
`Gateway.run_pending`을 돈다. 자리가 나면 기다리던 대화의 첫 작업을 올려 시작한다. 이 스레드가 도는 동안 사용자가 보는
대화가 바뀌어도 이 스레드는 자기 대화의 값만 본다."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from ohbuba.kernel.context import bind_conversation


def run_one(gateway: Any, kernel: Any, handler: Callable[[Any], None]) -> bool:
    """상한 1: 일이 있는 대화 하나의 작업을 이 스레드에서 처리한다(폰 전용 대화가 생기면 대화가 둘이 된다). 없으면 False."""
    states = gateway.task_states
    state = next((s for s in states if s.queue.running is not None), None) or next(
        (s for s in states if s.queue.start_next() is not None), None)
    if state is None:
        return False
    if len(states) == 1:
        gateway.run_pending(handler)
        return True
    ctx = kernel.context_for(state.conversation_id) if state.conversation_id else kernel.contexts[0]
    if ctx is None:  # 그 대화가 닫혔다: 남은 작업은 버린다
        state.queue.clear_waiting()
        state.queue.finish()
        return True
    with bind_conversation(gateway, kernel, ctx):
        try:
            gateway.run_pending(handler)
        except Exception:
            gateway.queue.finish()  # 같은 작업을 다시 잡아 같은 오류를 되풀이하지 않게
            raise
    return True


class ConversationWorkers:
    def __init__(self, gateway: Any, kernel: Any, handler: Callable[[Any], None]) -> None:
        self._gateway = gateway
        self._kernel = kernel
        self._handler = handler
        self._threads: dict[int, threading.Thread] = {}  # 작업 상태 → 그 대화의 작업 스레드

    def _context_of(self, state: Any) -> Any:
        cid = state.conversation_id
        return self._kernel.context_for(cid) if cid else self._kernel.contexts[0]

    def step(self) -> bool:
        """쉬는 대화에 자리가 났으면 기다리던 작업을 올리고, 일이 있는데 스레드가 없으면 시작한다. 하나라도 일 중이면 True."""
        busy = False
        for state in self._gateway.task_states:
            queue = state.queue
            if queue.running is None:
                queue.start_next()
            if queue.running is None:
                continue
            busy = True
            thread = self._threads.get(id(state))
            if thread is not None and thread.is_alive():
                continue
            ctx = self._context_of(state)
            if ctx is None:
                continue
            thread = threading.Thread(target=self._work, args=(ctx,), name="ohbuba-conversation", daemon=True)
            self._threads[id(state)] = thread
            thread.start()
        return busy

    def _work(self, ctx: Any) -> None:
        try:
            with bind_conversation(self._gateway, self._kernel, ctx):
                self._gateway.run_pending(self._handler)
        except Exception as exc:  # noqa: BLE001 - 한 대화의 스레드 오류가 다른 대화를 멈추지 않게
            log = getattr(self._gateway, "log", None)
            if log is not None:
                log.write(f"대화 작업 스레드 오류: {type(exc).__name__}\n")
            with bind_conversation(self._gateway, self._kernel, ctx):
                if self._gateway.queue.running is not None:
                    self._gateway.queue.finish()  # 같은 작업을 되풀이하지 않게 그 작업은 끝낸다

    def running_info(self) -> dict[str, Any] | None:
        """끊김 기록용: 일 중이거나 기다리는 작업이 있으면 (채널, 대기 수)를 돌려준다."""
        states = self._gateway.task_states
        running = [s for s in states if s.queue.running is not None]
        waiting = sum(s.queue.waiting() for s in states)
        if not running and not waiting:
            return None
        channel = running[0].queue.running.channel if running else "web"
        return {"channel": channel, "running": bool(running), "waiting": waiting}

    def alive(self) -> bool:
        return any(t.is_alive() for t in self._threads.values())
