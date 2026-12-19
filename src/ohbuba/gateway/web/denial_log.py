"""웹 서버가 거부한 요청의 감사 기록 상한(2F-11).

같은 사유(상태, 방식, 경로 종류, 거부 문구)는 창(기본 60초)에 한 번만 기록하고 그 사이의 횟수를 센다.
첫 거부는 바로 기록한다. 창 안의 반복은 메모리에서만 세고, 창이 끝난 뒤(다음 거부가 올 때 또는 서버가 꺼질 때)
"같은 사유 N회 추가" 한 줄로 남긴다. 무엇을 거부할지는 여기서 정하지 않는다(기록 방식만 다룬다).
요청에서 온 값은 기록에 쓰지 않는다: 경로는 아는 경로나 `/api/이름` 모양만 남기고 나머지는 "기타 경로"로 줄인다.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass

WINDOW_SEC = 60.0  # 같은 사유를 한 번만 적는 시간(10~3600초로 맞춘다)
MAX_KEYS = 500  # 메모리에 들고 있는 서로 다른 사유 수. 넘으면 "기타" 사유에 합친다
MAX_ROWS_PER_MIN = 60  # 분당 기록 행 수. 넘으면 그 분의 나머지는 "기타 거부 N회" 한 행으로 합친다
_OTHER_KEY = ("*", "*", "*", "*")
_API_PATH = re.compile(r"^/api/[a-z][a-z0-9-]{0,23}$")
_METHODS = frozenset({"GET", "POST", "HEAD", "PUT", "DELETE", "OPTIONS", "PATCH"})
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
TEXT_MAX = 80  # 거부 문구는 코드가 정한 짧은 글이지만, 혹시 길어지면 자른다


def path_kind(path: str, known: frozenset[str]) -> str:
    """경로 종류. 아는 경로와 `/api/이름`만 그대로 두고, 그 밖(토큰이 섞였을 수 있는 경로 포함)은 하나로 합친다."""
    if path in known or _API_PATH.match(path):
        return path
    return "기타 경로"


def clean(text: str) -> str:
    return _CONTROL.sub("", text)[:TEXT_MAX]


@dataclass
class _Entry:
    start: float
    detail: str
    count: int = 0  # 창 안에서 기록하지 않고 센 횟수


class DenialLog:
    def __init__(self, write: Callable[[str], None], monotonic: Callable[[], float], *, window_sec: float = WINDOW_SEC,
                 max_keys: int = MAX_KEYS, max_rows_per_min: int = MAX_ROWS_PER_MIN) -> None:
        self._write_row = write
        self._now = monotonic
        self._window = max(10.0, min(3600.0, float(window_sec)))
        self._max_keys = max_keys
        self._max_rows = max_rows_per_min
        self._entries: dict[tuple[str, str, str, str], _Entry] = {}
        self._minute: int | None = None
        self._rows_this_minute = 0
        self._overflow = 0  # 이번 분에 상한 때문에 기록하지 못한 거부 수
        self._lock = threading.Lock()

    def record(self, status: int, method: str, path: str, message: str, known: frozenset[str]) -> None:
        method = method if method in _METHODS else "기타"
        kind = path_kind(path, known)
        message = clean(message)
        key = (str(int(status)), method, kind, message)
        detail = f"{key[0]} {method} {kind}: {message}"
        with self._lock:
            now = self._now()
            self._roll_minute(now)
            self._expire(now)
            if key not in self._entries and len(self._entries) >= self._max_keys:
                key, detail = _OTHER_KEY, "기타 사유의 거부(서로 다른 사유가 너무 많아 합침)"
            entry = self._entries.get(key)
            if entry is not None:  # 창 안(창이 끝난 것은 위에서 정리했다)
                entry.count += 1
                return
            self._entries[key] = _Entry(now, detail)
            self._emit(detail)

    def flush(self) -> None:
        """서버가 꺼질 때: 세어 둔 횟수와 상한 때문에 못 쓴 거부 수를 남긴다."""
        with self._lock:
            for entry in self._entries.values():
                if entry.count:
                    self._write_row(f"{entry.detail} · 같은 사유 {entry.count}회 추가")
                    entry.count = 0
            self._write_overflow()

    # 아래는 잠금 안에서 부른다
    def _write_overflow(self) -> None:
        if self._overflow:
            self._write_row(f"기타 거부 {self._overflow}회(분당 기록 상한 {self._max_rows}행을 넘음)")
            self._overflow = 0

    def _roll_minute(self, now: float) -> None:
        minute = int(now // 60)
        if minute != self._minute:
            self._write_overflow()
            self._minute, self._rows_this_minute = minute, 0

    def _expire(self, now: float) -> None:
        """창이 끝난 사유는 횟수를 남기고 지운다(사유 수가 늘기만 하지 않게)."""
        for key in [k for k, e in self._entries.items() if now - e.start >= self._window]:
            entry = self._entries.pop(key)
            if entry.count:
                self._emit(f"{entry.detail} · 같은 사유 {entry.count}회 추가", entry.count)

    def _emit(self, detail: str, weight: int = 1) -> None:
        if self._rows_this_minute >= self._max_rows:
            self._overflow += weight
            return
        self._rows_this_minute += 1
        self._write_row(detail)
