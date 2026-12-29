"""감사 기록. 도구 인자는 비밀을 가리고 긴 값은 잘라서 남긴다(원문 전체의 SHA-256은 action_hash에 둔다).

승인, 거절, 경고, 실행 결과를 함께 적고, 재시작 규칙을 위한 실행 의도와 완료 표시도 여기에 둔다.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ohbuba.clock import Clock, SystemClock
from ohbuba.dbconn import SharedDb, fetchall, fetchone
from ohbuba.safety.secrets import redact

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    session_id TEXT NOT NULL,
    run_id INTEGER,
    kind TEXT NOT NULL,       -- call | warning | approval | denial | tool_error | result | read_outside | commit | recovery | web_search | check_failed | signal | known_host | known_cmd
    tool TEXT NOT NULL DEFAULT '',
    args TEXT NOT NULL DEFAULT '',   -- 도구 인자(JSON): 비밀 가림, 500자 초과 문자열은 잘림, 파일 쓰기 본문은 해시만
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


ARG_LIMIT = 500  # 문자열 값이 이보다 길면 앞부분만 남긴다
BODY_KEYS = {"files_edit": ("old_text", "new_text")}  # 파일 쓰기 도구의 본문: 길이와 해시만 남긴다


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _clip(text: str) -> str:
    return text if len(text) <= ARG_LIMIT else f"{text[:ARG_LIMIT]}…({len(text) - ARG_LIMIT}자 생략)"


def shrink_args(tool: str, args: str) -> str:
    """감사 표에 넣을 인자: 비밀을 먼저 가리고, 긴 문자열은 자르고, 파일 쓰기 본문은 길이와 해시로 바꾼다."""
    try:
        data = json.loads(args)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return _clip(redact(args))
    for key in BODY_KEYS.get(tool, ()):
        if isinstance(data.get(key), str):
            data[key] = f"(본문 저장 안 함: {len(data[key])}자, sha256:{_sha(data[key])[:16]})"
    masked = redact(json.dumps(data, ensure_ascii=False))
    try:
        clean = json.loads(masked)
    except ValueError:  # 가리기가 JSON을 깨뜨린 드문 경우: 문자열로 남긴다
        return _clip(masked)
    return json.dumps({k: _clip(v) if isinstance(v, str) else v for k, v in clean.items()}, ensure_ascii=False,
                      sort_keys=True)


@dataclass(frozen=True)
class Intent:
    id: int
    session_id: str
    tool: str
    args: str
    action_hash: str


MASK_FAILED = "[가리기 실패]"


class AuditLog:
    def __init__(self, db_path: Path, session_id: str, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self._session_id = session_id
        self.maskers: list[Callable[[str], str]] = []  # 기록에 쓰기 전 글에서 비밀 값을 가리는 함수들(게이트가 넣는다, 2F-55 PR 1). 해시는 가리기 전 원본으로 만든다
        self.session_id_fn: Callable[[], str | None] | None = None  # 지금 대화의 session_id(커널이 넣는다, 2F-54 PR 2)
        self._own_ids = {session_id}  # 이 프로세스가 기록에 쓴 session_id들(대화마다 다를 수 있다)
        db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # 처음 만드는 상태 폴더는 소유자만(점검 B S14)
        self._db = SharedDb(db_path)
        self._db.executescript(SCHEMA)

    @property
    def session_id(self) -> str:
        """기록에 쓸 session_id. 대화마다 따로 있으면 지금 대화의 것, 아니면 처음 받은 값."""
        fn = self.session_id_fn
        sid = fn() if fn is not None else None
        if sid:
            self._own_ids.add(sid)
            return sid
        return self._session_id

    @session_id.setter
    def session_id(self, value: str) -> None:
        self._session_id = value
        self._own_ids.add(value)

    def close(self) -> None:
        self._db.close()

    def write(self, kind: str, *, run_id: int | None = None, tool: str = "", args: str = "",
              action_hash: str = "", ok: bool | None = None, detail: str = "") -> int:
        if args and not action_hash:
            action_hash = _sha(args)  # 원본 전체 인자의 해시(나중에 같은 호출인지 대조)
        args, detail = self._mask(args), self._mask(detail)
        with self._db:
            cur = self._db.execute(
                "INSERT INTO audit (ts, session_id, run_id, kind, tool, args, action_hash, ok, detail)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (self._clock.time(), self.session_id, run_id, kind, tool, shrink_args(tool, args), action_hash,
                 None if ok is None else int(ok), redact(detail)),
            )
        return int(cur.lastrowid or 0)

    def _mask(self, text: str) -> str:
        try:
            for fn in self.maskers:
                text = fn(text)
        except Exception:  # 가리기가 실패해도 기록은 남기되 원문은 쓰지 않는다
            return MASK_FAILED if text else text
        return text

    def now(self) -> float:
        return self._clock.time()

    def first_ts(self, kinds: tuple[str, ...]) -> float | None:
        marks = ",".join("?" for _ in kinds)
        row = fetchone(self._db, f"SELECT MIN(ts) FROM audit WHERE kind IN ({marks})", kinds)
        return None if row is None or row[0] is None else float(row[0])

    def has(self, kind: str, detail: str) -> bool:
        return fetchone(self._db, "SELECT 1 FROM audit WHERE kind = ? AND detail = ? LIMIT 1", (kind, detail)) is not None

    def last_id(self) -> int:
        """감사 표의 마지막 줄 번호(비어 있으면 0)."""
        row = fetchone(self._db, "SELECT MAX(id) FROM audit")
        return int(row[0]) if row is not None and row[0] is not None else 0

    def denials_after(self, last_id: int) -> list[sqlite3.Row]:
        """last_id보다 뒤에 생긴 거부 줄만 읽는다(표 전체를 읽지 않는다)."""
        return fetchall(self._db, "SELECT * FROM audit WHERE id > ? AND kind = 'denial' ORDER BY id",
                                (int(last_id),))

    def denial_details(self, run_id: int) -> list[str]:
        """이 실행의 거부 줄에 적힌 이유(개선 후보 수집)."""
        rows = fetchall(self._db, "SELECT detail FROM audit WHERE kind = 'denial' AND run_id = ?", (run_id,))
        return [str(r["detail"] or "") for r in rows]

    def denied_after(self, last_id: int, run_id: int) -> bool:
        """last_id보다 뒤에 이 실행의 거부 줄이 있는가."""
        return fetchone(self._db, "SELECT 1 FROM audit WHERE id > ? AND kind = 'denial' AND run_id = ? LIMIT 1",
                                (int(last_id), int(run_id))) is not None

    def run_rows(self, run_id: int, kinds: tuple[str, ...]) -> list[sqlite3.Row]:
        """한 실행의 줄 가운데 고른 종류만 순서대로."""
        marks = ",".join("?" for _ in kinds)
        return fetchall(self._db, f"SELECT * FROM audit WHERE run_id = ? AND kind IN ({marks}) ORDER BY id",
                        (int(run_id), *kinds))

    def rows(self, kind: str | None = None) -> list[sqlite3.Row]:
        if kind:
            return fetchall(self._db, "SELECT * FROM audit WHERE kind = ? ORDER BY id", (kind,))
        return fetchall(self._db, "SELECT * FROM audit ORDER BY id")

    # ---- 재시작 규칙: 실행 의도와 완료 표시
    def begin_intent(self, *, run_id: int | None, tool: str, args: str, action_hash: str) -> int:
        with self._db:
            cur = self._db.execute(
                "INSERT INTO intents (ts, session_id, run_id, tool, args, action_hash, status)"
                " VALUES (?,?,?,?,?,?, 'pending')",
                (self._clock.time(), self.session_id, run_id, tool, redact(self._mask(args)), action_hash),
            )
        return int(cur.lastrowid or 0)

    def finish_intent(self, intent_id: int, status: str = "done") -> None:
        with self._db:
            self._db.execute("UPDATE intents SET status = ?, finished_ts = ? WHERE id = ?",
                             (status, self._clock.time(), intent_id))

    def pending_intents(self) -> list[Intent]:
        """완료 표시가 없는 이전 세션의 실행 의도(강제 종료 등으로 끝을 못 본 것).
        이 프로세스의 다른 대화가 지금 하고 있는 일은 이전 세션의 것이 아니다(대화마다 session_id가 달라도 제외한다)."""
        _ = self.session_id  # 지금 대화의 값도 이 프로세스의 것으로 센다
        own = sorted(self._own_ids)
        marks = ",".join("?" for _ in own)
        rows = fetchall(self._db,
            f"SELECT * FROM intents WHERE status = 'pending' AND session_id NOT IN ({marks}) ORDER BY id",
            tuple(own),
        )
        return [Intent(r["id"], r["session_id"], r["tool"], r["args"], r["action_hash"]) for r in rows]

    def intent_status(self, intent_id: int) -> str:
        return str(fetchone(self._db, "SELECT status FROM intents WHERE id = ?", (intent_id,))["status"])
