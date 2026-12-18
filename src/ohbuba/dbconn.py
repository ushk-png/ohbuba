"""여러 스레드가 함께 쓰는 SQLite 연결.

웹 서버 스레드(상태 화면)와 작업 스레드(커널)가 같은 기록 파일을 쓰므로, 연결을 스레드 밖에서도 쓸 수 있게 열고
한 번에 한 스레드만 실행하도록 잠근다. `with db:`는 그 블록 전체(커밋까지)를 잠근다.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Any


def restrict_permissions(path: Path) -> None:
    """기록 파일과 같은 폴더의 -wal, -shm 파일을 소유자만 읽고 쓰게(600) 한다. 감사 표가 도구 인자 원문을 담기 때문이다.

    Windows에는 의미 있는 권한 비트가 없어 건너뛴다(오류 없음). 이미 있는 644 파일도 열 때 고친다."""
    if os.name == "nt":
        return
    for suffix in ("", "-wal", "-shm"):
        target = Path(str(path) + suffix)
        try:
            if target.exists():
                os.chmod(target, 0o600)
        except OSError:
            pass  # 남의 파일이거나 지원하지 않는 파일 시스템: 열기를 막지 않는다


class SharedDb:
    def __init__(self, path: Path) -> None:
        self._lock = threading.RLock()
        if os.name != "nt" and str(path) != ":memory:" and not Path(path).exists():
            os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))  # 만드는 순간부터 600(-wal, -shm은 이 파일의 권한을 따른다)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA secure_delete=ON")  # 지운 글을 빌드 기본값에 기대지 않고 덮어 지운다(점검 B S4)
        restrict_permissions(Path(path))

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
