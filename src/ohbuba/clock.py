"""시계는 인터페이스 뒤에 둔다. 시험에서는 가짜 시계로 바꾼다."""

from __future__ import annotations

import time
from typing import Protocol


class Clock(Protocol):
    def monotonic(self) -> float:
        """경과 시간 측정용(되감기지 않음)."""

    def time(self) -> float:
        """기록에 남기는 벽시계 시각(초)."""


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def time(self) -> float:
        return time.time()
