"""observe: 호출마다 토큰, 지연, 캐시 적중을 SQLite(WAL)에 기록한다."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from ohbuba.clock import Clock, SystemClock
from ohbuba.models.base import Usage
from ohbuba.safety.secrets import redact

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
CREATE TABLE IF NOT EXISTS tool_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    name TEXT NOT NULL,
    args_hash TEXT NOT NULL,        -- 인자 원문은 저장하지 않는다(감사 기록은 3단계)
    ok INTEGER NOT NULL,
    truncated INTEGER NOT NULL DEFAULT 0,
    reread INTEGER NOT NULL DEFAULT 0,
    repeat_n INTEGER NOT NULL DEFAULT 1,
    latency_sec REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS failure_cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    ts REAL NOT NULL,
    wrong_result TEXT NOT NULL,
    catching_check TEXT NOT NULL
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
        self._migrate()

    def _migrate(self) -> None:
        """이전 단계에서 만든 DB에 새 열을 더한다."""
        have = {r["name"] for r in self._db.execute("PRAGMA table_info(runs)")}
        with self._db:
            for column, ddl in (
                ("success", "INTEGER"),
                ("user_fixes", "INTEGER NOT NULL DEFAULT 0"),
                ("redos", "INTEGER NOT NULL DEFAULT 0"),
                ("review_used", "INTEGER NOT NULL DEFAULT 0"),
                ("review_fixes", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if column not in have:
                    self._db.execute(f"ALTER TABLE runs ADD COLUMN {column} {ddl}")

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
                (run_id, self._clock.time(), kind, redact(detail)),
            )

    def record_tool_call(self, *, run_id: int, name: str, args_hash: str, ok: bool, truncated: bool,
                         reread: bool, repeat_n: int, latency_sec: float) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO tool_calls (run_id, name, args_hash, ok, truncated, reread, repeat_n,"
                " latency_sec) VALUES (?,?,?,?,?,?,?,?)",
                (run_id, name, args_hash, int(ok), int(truncated), int(reread), repeat_n, latency_sec),
            )

    # ---- 사용자 평가(성공 여부, 고친 횟수, 다시 시킨 횟수)와 실패 사례
    def set_success(self, run_id: int, success: bool) -> None:
        with self._db:
            self._db.execute("UPDATE runs SET success = ? WHERE id = ?", (int(success), run_id))

    def add_redo(self, run_id: int) -> None:
        with self._db:
            self._db.execute("UPDATE runs SET redos = redos + 1 WHERE id = ?", (run_id,))

    def mark_review(self, run_id: int) -> None:
        with self._db:
            self._db.execute("UPDATE runs SET review_used = 1 WHERE id = ?", (run_id,))

    def add_review_fix(self, run_id: int) -> None:
        with self._db:
            self._db.execute(
                "UPDATE runs SET review_used = 1, review_fixes = review_fixes + 1 WHERE id = ?",
                (run_id,),
            )

    def add_user_fix(self, run_id: int, wrong_result: str, catching_check: str) -> None:
        """사용자가 결과를 고칠 때마다 '잘못된 결과와 그것을 잡을 검사'를 한 줄로 저장한다(재생은 4단계)."""
        with self._db:
            self._db.execute("UPDATE runs SET user_fixes = user_fixes + 1 WHERE id = ?", (run_id,))
            self._db.execute(
                "INSERT INTO failure_cases (run_id, ts, wrong_result, catching_check) VALUES (?,?,?,?)",
                (run_id, self._clock.time(), wrong_result, catching_check),
            )

    # ---- 집계
    def run_tokens(self, run_id: int) -> int:
        row = self._db.execute(
            "SELECT COALESCE(SUM(COALESCE(input_tokens,0)+COALESCE(output_tokens,0)),0) AS n"
            " FROM calls WHERE run_id = ?", (run_id,)).fetchone()
        return int(row["n"])

    def extra_cost_ratio(self, run_id: int) -> float | None:
        """부가 비용 비율 = (용도가 chat이 아닌 호출의 토큰) ÷ (chat 호출의 토큰). 분모가 0이면 None."""
        row = self._db.execute(
            "SELECT"
            " COALESCE(SUM(CASE WHEN purpose != 'chat' THEN COALESCE(input_tokens,0)+COALESCE(output_tokens,0) END),0) AS extra,"
            " COALESCE(SUM(CASE WHEN purpose = 'chat' THEN COALESCE(input_tokens,0)+COALESCE(output_tokens,0) END),0) AS base"
            " FROM calls WHERE run_id = ?", (run_id,)).fetchone()
        return None if row["base"] == 0 else row["extra"] / row["base"]

    def spend_usd_since(self, since_ts: float, prices: dict[str, float | None]) -> float | None:
        """since_ts 이후의 환산 비용(공개 가격표 기준이며 청구액이 아님). 가격표가 없으면 None."""
        price_in, price_out = prices.get("input"), prices.get("output")
        if price_in is None or price_out is None:
            return None
        price_cached = prices.get("cached_input")
        price_cached = price_in if price_cached is None else price_cached
        row = self._db.execute(
            "SELECT COALESCE(SUM(COALESCE(input_tokens,0)),0) AS i,"
            " COALESCE(SUM(COALESCE(cached_tokens,0)),0) AS c,"
            " COALESCE(SUM(COALESCE(output_tokens,0)),0) AS o FROM calls WHERE started_at >= ?",
            (since_ts,)).fetchone()
        uncached = max(row["i"] - row["c"], 0)
        return (uncached * price_in + row["c"] * price_cached + row["o"] * price_out) / 1_000_000

    # 읽기용 (시험과 보고서)
    def rows(self, table: str, **where: Any) -> list[dict[str, Any]]:
        if table not in {"runs", "calls", "events", "tool_calls", "failure_cases"}:
            raise ValueError(table)
        clause = " AND ".join(f"{k} = ?" for k in where) or "1"
        cur = self._db.execute(f"SELECT * FROM {table} WHERE {clause} ORDER BY id", tuple(where.values()))
        return [dict(r) for r in cur.fetchall()]
