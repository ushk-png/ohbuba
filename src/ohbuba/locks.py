"""대화가 둘 이상 겹쳐 돌 때를 위한 잠금(2F-54 PR 5). 한 프로세스 안의 `threading` 잠금만 쓴다(세 OS 같은 동작).

원칙: 덮어쓰지도 거절하지도 않는다. 다른 대화가 쓰는 중이면 **대기 안내를 한 줄 보내고**, 끝나면 이어서 한다.
상한 1(대화 하나)에서는 잠금이 비어 있어 기다림이 생기지 않는다.
- 작업카드: `workbench`가 `load()`→`save()`를 한 구간으로 묶는다(`WORKBENCH`).
- 작업 폴더: 같은 폴더에 쓰는 도구(`WRITE_TOOLS`)는 한 번에 하나(`folder_lock`).
- 모델 호출: 오늘 남은 예산이 호출 두 번 값보다 작을 때만 한 번에 하나(`BudgetGate`).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

WRITE_TOOLS = frozenset({"files_edit", "files_delete", "files_move", "shell_run"})  # 작업 폴더 안을 바꾸는 도구

WORKBENCH = threading.RLock()  # 작업카드 파일(`tasks`) 하나에 대한 잠금(같은 스레드의 겹쳐 부르기는 허용)

_notifier = threading.local()
_folders: dict[str, threading.Lock] = {}
_folders_guard = threading.Lock()


def set_notifier(fn: Callable[[str], None] | None) -> None:
    """이 스레드가 기다리게 되면 한 줄을 보낼 함수(진행 표시). 실행 스레드가 시작할 때 정하고 끝나면 비운다."""
    _notifier.fn = fn


def _say(text: str) -> None:
    fn = getattr(_notifier, "fn", None)
    if fn is not None:
        try:
            fn(text)
        except Exception:  # noqa: BLE001 - 안내 실패가 작업을 멈추지 않는다
            pass


def acquire(lock: Any, text: str) -> None:
    """잠금을 얻는다. 이미 다른 곳이 쥐고 있으면 안내를 한 줄 보내고 끝날 때까지 기다린다."""
    if not lock.acquire(blocking=False):
        _say(text)
        lock.acquire()


@contextmanager
def hold(lock: Any, text: str):
    acquire(lock, text)
    try:
        yield
    finally:
        lock.release()


def folder_lock(root: str) -> threading.Lock:
    with _folders_guard:
        return _folders.setdefault(root, threading.Lock())


class BudgetGate:
    """일일 예산 확인과 기록 사이의 경쟁을 막는다. 남은 한도가 '가장 비쌌던 호출 두 번' 값보다 작을 때만 직렬화한다.

    기준 값은 오늘 실제로 기록된 호출 비용(`calls.cost_usd`)의 최댓값이다. 가격을 새로 지어내지 않는다."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held = threading.local()

    def near(self, remaining: float | None, biggest_call: float | None) -> bool:
        return remaining is not None and biggest_call is not None and biggest_call > 0 and remaining < 2 * biggest_call

    def enter(self, remaining: float | None, biggest_call: float | None, text: str) -> bool:
        if getattr(self._held, "on", False) or not self.near(remaining, biggest_call):
            return False
        acquire(self._lock, text)
        self._held.on = True
        return True

    def leave(self) -> None:
        if getattr(self._held, "on", False):
            self._held.on = False
            self._lock.release()

    @property
    def holding(self) -> bool:
        return bool(getattr(self._held, "on", False))


BUDGET = BudgetGate()

WORKBENCH_WAIT = "다른 대화가 같은 작업카드를 고치는 중이라 순서를 기다려요."
FOLDER_WAIT = "다른 대화가 이 작업 폴더에 쓰는 중이라 순서를 기다려요."
BUDGET_WAIT = "오늘 예산이 얼마 남지 않아, 다른 대화의 모델 호출이 끝나기를 기다려요."
