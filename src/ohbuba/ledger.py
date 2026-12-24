"""지시·결정 장부. 쓰기는 인용 검증 함수를 거친다.

검사로 만들 수 없는 지시와 결정만 남긴다. 지시는 사용자 메시지의 원문 구절을 인용해야 하고,
코드가 그 구절이 사용자 메시지에 실제로 있는지 확인한다. 없으면 "미확인 지시"로 보류된다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from ohbuba.clock import Clock, SystemClock
from ohbuba.dbconn import SharedDb
from ohbuba.safety.secrets import redact

MIN_QUOTE_CHARS = 4

SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    kind TEXT NOT NULL,            -- instruction | decision
    text TEXT NOT NULL,
    quote TEXT,
    source TEXT NOT NULL,          -- 사용자 | 에이전트
    status TEXT NOT NULL,          -- active | pending | rejected
    created_at REAL NOT NULL
);
"""


def _normalize(text: str) -> str:
    """유니코드 정규화(한글 NFD/NFC 차이)와 공백 접기. 글자 자체는 바꾸지 않는다."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()


def verify_quote(quote: str, user_texts: Iterable[str]) -> bool:
    """인용 구절이 사용자 메시지 중 하나에 실제로 들어 있는가."""
    needle = _normalize(quote)
    if len(needle) < MIN_QUOTE_CHARS:
        return False
    return any(needle in _normalize(text) for text in user_texts)


@dataclass(frozen=True)
class LedgerEntry:
    id: int
    session_id: str
    kind: str
    text: str
    quote: str | None
    source: str
    status: str


class Ledger:
    def __init__(self, db_path: Path, session_id: str, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self._session_id = session_id
        # 지금 대화의 번호(conversation_id)를 돌려주는 함수(커널이 넣는다). 있으면 지시·결정이 대화마다 따로 보인다(2F-54 PR 8a-2).
        # 저장 형식은 그대로다: 같은 session_id 열에 그 대화의 번호를 쓴다(AuditLog의 session_id_fn과 같은 방식).
        self.session_id_fn: Callable[[], str | None] | None = None
        db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # 처음 만드는 상태 폴더는 소유자만(점검 B S14)
        self._db = SharedDb(db_path)
        self._db.executescript(SCHEMA)

    @property
    def session_id(self) -> str:
        current = self.session_id_fn() if self.session_id_fn is not None else None
        return current or self._session_id

    def close(self) -> None:
        self._db.close()

    def _insert(self, kind: str, text: str, quote: str | None, source: str, status: str) -> LedgerEntry:
        with self._db:
            cur = self._db.execute(
                "INSERT INTO ledger (session_id, kind, text, quote, source, status, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (self.session_id, kind, redact(text), redact(quote) if quote else quote, source, status,
                 self._clock.time()),
            )
        return self._get(int(cur.lastrowid or 0))

    def _get(self, entry_id: int) -> LedgerEntry:
        row = self._db.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
        return LedgerEntry(**{k: row[k] for k in LedgerEntry.__dataclass_fields__})

    # ---- 쓰기 (모델 경로는 인용 검증을 거친다)
    def record_instruction(self, text: str, quote: str, user_texts: Iterable[str]) -> LedgerEntry:
        verified = verify_quote(quote, user_texts)
        return self._insert("instruction", text, quote, "에이전트", "active" if verified else "pending")

    def record_decision(self, text: str) -> LedgerEntry:
        return self._insert("decision", text, None, "에이전트", "active")

    # ---- 사용자가 직접 쓰는 경로
    def add_user_instruction(self, text: str) -> LedgerEntry:
        return self._insert("instruction", text, None, "사용자", "active")

    def confirm(self, entry_id: int) -> LedgerEntry | None:
        entry = self._find(entry_id, "pending")
        if entry is None:
            return None
        with self._db:
            self._db.execute("UPDATE ledger SET status = 'active', source = ? WHERE id = ?",
                             ("사용자 확정", entry_id))
        return self._get(entry_id)

    def reject(self, entry_id: int) -> LedgerEntry | None:
        entry = self._find(entry_id, "pending") or self._find(entry_id, "active")
        if entry is None:
            return None
        with self._db:
            self._db.execute("UPDATE ledger SET status = 'rejected' WHERE id = ?", (entry_id,))
        return self._get(entry_id)

    def _find(self, entry_id: int, status: str) -> LedgerEntry | None:
        row = self._db.execute(
            "SELECT id FROM ledger WHERE id = ? AND session_id = ? AND status = ?",
            (entry_id, self.session_id, status),
        ).fetchone()
        return self._get(entry_id) if row else None

    # ---- 읽기
    def entries(self, *, kind: str | None = None, status: str = "active") -> list[LedgerEntry]:
        sql = "SELECT id FROM ledger WHERE session_id = ? AND status = ?"
        params: list[object] = [self.session_id, status]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        rows = self._db.execute(sql + " ORDER BY id", params).fetchall()
        return [self._get(r["id"]) for r in rows]
