"""여러 스레드가 함께 쓰는 SQLite 연결.

웹 서버 스레드(상태 화면)와 작업 스레드(커널)가 같은 기록 파일을 쓰므로, 연결을 스레드 밖에서도 쓸 수 있게 열고
한 번에 한 스레드만 실행하도록 잠근다. `with db:`는 그 블록 전체(커밋까지)를 잠근다.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any


class SharedDb:
    def __init__(self, path: Path) -> None:
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")

    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def executescript(self, script: str) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.executescript(script)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> SharedDb:
        self._lock.acquire()
        self._conn.__enter__()
        return self

    def __exit__(self, *exc: Any) -> bool | None:
        try:
            return self._conn.__exit__(*exc)
        finally:
            self._lock.release()
