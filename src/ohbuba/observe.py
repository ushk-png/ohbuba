"""observe: 호출마다 토큰, 지연, 캐시 적중을 SQLite(WAL)에 기록한다."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from ohbuba.clock import Clock, SystemClock
from ohbuba.models.base import Usage

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    started_at REAL NOT NULL,
    ended_at REAL,
    status TEXT NOT NULL DEFAULT 'running'
);
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    session_id TEXT NOT NULL,
    conv_id TEXT NOT NULL,
    purpose TEXT NOT NULL,
    model TEXT NOT NULL,
    started_at REAL NOT NULL,
    latency_sec REAL NOT NULL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cached_tokens INTEGER,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    slow INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
"""


class Observer:
    def __init__(self, db_path: Path, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    def start_run(self, session_id: str) -> int:
        with self._db:
            cur = self._db.execute(
                "INSERT INTO runs (session_id, started_at) VALUES (?, ?)",
                (session_id, self._clock.time()),
            )
        return int(cur.lastrowid or 0)

    def end_run(self, run_id: int, status: str) -> None:
        with self._db:
            self._db.execute(
                "UPDATE runs SET ended_at = ?, status = ? WHERE id = ?",
                (self._clock.time(), status, run_id),
            )

    def record_call(
        self,
        *,
        run_id: int,
        session_id: str,
        conv_id: str,
        purpose: str,
        model: str,
        started_at: float,
        latency_sec: float,
        usage: Usage,
        tool_calls: int,
        slow: bool,
    ) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO calls (run_id, session_id, conv_id, purpose, model, started_at,"
                " latency_sec, input_tokens, output_tokens, cached_tokens, tool_calls, slow)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id, session_id, conv_id, purpose, model, started_at, latency_sec,
                    usage.input_tokens, usage.output_tokens, usage.cached_tokens,
                    tool_calls, int(slow),
                ),
            )

    def record_event(self, run_id: int, kind: str, detail: str = "") -> None:
        """kind: 'slow_call'(느림, 계속 진행 중) 또는 'time_limit'(멈춤, 코드가 끊음)을 따로 적는다."""
        with self._db:
            self._db.execute(
                "INSERT INTO events (run_id, ts, kind, detail) VALUES (?,?,?,?)",
                (run_id, self._clock.time(), kind, detail),
            )

    # 읽기용 (시험과 보고서)
    def rows(self, table: str, **where: Any) -> list[dict[str, Any]]:
        if table not in {"runs", "calls", "events"}:
            raise ValueError(table)
        clause = " AND ".join(f"{k} = ?" for k in where) or "1"
        cur = self._db.execute(f"SELECT * FROM {table} WHERE {clause} ORDER BY id", tuple(where.values()))
        return [dict(r) for r in cur.fetchall()]
