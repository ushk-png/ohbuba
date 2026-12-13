"""감사 기록. 도구 인자는 자르지 않고 원문으로 남긴다(비밀 값만 가린다).

승인, 거절, 경고, 실행 결과를 함께 적고, 재시작 규칙을 위한 실행 의도와 완료 표시도 여기에 둔다.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ohbuba.clock import Clock, SystemClock
from ohbuba.safety.secrets import redact

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    session_id TEXT NOT NULL,
    run_id INTEGER,
    kind TEXT NOT NULL,       -- call | warning | approval | denial | result | read_outside | commit | recovery | web_search | check_failed
    tool TEXT NOT NULL DEFAULT '',
    args TEXT NOT NULL DEFAULT '',   -- 도구 인자 원문(JSON, 자르지 않음)
    action_hash TEXT NOT NULL DEFAULT '',
    ok INTEGER,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS intents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    session_id TEXT NOT NULL,
    run_id INTEGER,
    tool TEXT NOT NULL,
    args TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    status TEXT NOT NULL,     -- pending | done | declined | redone
    finished_ts REAL
);
"""


@dataclass(frozen=True)
class Intent:
    id: int
    session_id: str
    tool: str
    args: str
    action_hash: str


class AuditLog:
    def __init__(self, db_path: Path, session_id: str, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self.session_id = session_id
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    def write(self, kind: str, *, run_id: int | None = None, tool: str = "", args: str = "",
              action_hash: str = "", ok: bool | None = None, detail: str = "") -> int:
        with self._db:
            cur = self._db.execute(
                "INSERT INTO audit (ts, session_id, run_id, kind, tool, args, action_hash, ok, detail)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (self._clock.time(), self.session_id, run_id, kind, tool, redact(args), action_hash,
                 None if ok is None else int(ok), redact(detail)),
            )
        return int(cur.lastrowid or 0)

    def rows(self, kind: str | None = None) -> list[sqlite3.Row]:
        if kind:
            return self._db.execute("SELECT * FROM audit WHERE kind = ? ORDER BY id", (kind,)).fetchall()
        return self._db.execute("SELECT * FROM audit ORDER BY id").fetchall()

    # ---- 재시작 규칙: 실행 의도와 완료 표시
    def begin_intent(self, *, run_id: int | None, tool: str, args: str, action_hash: str) -> int:
        with self._db:
            cur = self._db.execute(
                "INSERT INTO intents (ts, session_id, run_id, tool, args, action_hash, status)"
                " VALUES (?,?,?,?,?,?, 'pending')",
                (self._clock.time(), self.session_id, run_id, tool, redact(args), action_hash),
            )
        return int(cur.lastrowid or 0)

    def finish_intent(self, intent_id: int, status: str = "done") -> None:
        with self._db:
            self._db.execute("UPDATE intents SET status = ?, finished_ts = ? WHERE id = ?",
                             (status, self._clock.time(), intent_id))

    def pending_intents(self) -> list[Intent]:
        """완료 표시가 없는 이전 세션의 실행 의도(강제 종료 등으로 끝을 못 본 것)."""
        rows = self._db.execute(
            "SELECT * FROM intents WHERE status = 'pending' AND session_id != ? ORDER BY id",
            (self.session_id,),
        ).fetchall()
        return [Intent(r["id"], r["session_id"], r["tool"], r["args"], r["action_hash"]) for r in rows]

    def intent_status(self, intent_id: int) -> str:
        return str(self._db.execute("SELECT status FROM intents WHERE id = ?", (intent_id,)).fetchone()["status"])
