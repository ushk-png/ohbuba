"""observe: 호출마다 토큰, 지연, 캐시 적중을 SQLite(WAL)에 기록한다."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ohbuba.clock import Clock, SystemClock
from ohbuba.dbconn import SharedDb
from ohbuba.models.base import Usage
from ohbuba.safety.secrets import redact
from ohbuba.supervisor.cases import MARK_COLUMNS
from ohbuba.supervisor.meta_rules import LONG_INPUT_TOKENS, input_band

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
    slow INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL,
    search_calls INTEGER,
    usage_known INTEGER NOT NULL DEFAULT 1,  -- 0: 공급자가 사용량을 보고하지 않음(토큰·비용 칸은 비워 둔다)
    status TEXT NOT NULL DEFAULT 'ok',  -- ok 또는 실패 종류(rate_limit:429 등). 오류 원문은 저장하지 않는다
    attempt INTEGER                     -- 실패한 시도의 시도 번호(1부터)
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
-- 알림 카드의 [무관함]·[실제 문제였음] 표시(하네스 묶음 3). 알림 번호는 events의 meta_card 줄 번호
CREATE TABLE IF NOT EXISTS notice_marks (
    notice_id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    mark TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
-- 합계 쿼리가 표 전체를 훑지 않게(점검 B C6)
CREATE INDEX IF NOT EXISTS calls_started_at ON calls(started_at);
CREATE INDEX IF NOT EXISTS calls_run_id ON calls(run_id);
CREATE INDEX IF NOT EXISTS calls_session_id ON calls(session_id);
"""


class Observer:
    def __init__(self, db_path: Path, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self.log: Any = None  # 운영 로그 출력(비밀 가림). CLI가 오류 출력을 넣는다
        self.record_failures = 0  # 기록하지 못한 호출 수(사용량 합계에서 빠진 호출, 2F-3에서 '미집계'로 보인다)
        db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # 처음 만드는 상태 폴더는 소유자만(점검 B S14)
        self._db = SharedDb(db_path)
        self._db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """이전 단계에서 만든 DB에 새 열을 더한다."""
        runs = {r["name"] for r in self._db.execute("PRAGMA table_info(runs)")}
        calls = {r["name"] for r in self._db.execute("PRAGMA table_info(calls)")}
        with self._db:
            for column, ddl in (
                ("success", "INTEGER"),
                ("user_fixes", "INTEGER NOT NULL DEFAULT 0"),
                ("redos", "INTEGER NOT NULL DEFAULT 0"),
                ("review_used", "INTEGER NOT NULL DEFAULT 0"),
                ("review_fixes", "INTEGER NOT NULL DEFAULT 0"),
                ("summary", "TEXT"),  # 실행 요약(JSON): 태그, 추론 토큰, 20만 이상 호출의 비용 비중 등
            ):
                if column not in runs:
                    self._db.execute(f"ALTER TABLE runs ADD COLUMN {column} {ddl}")
            if "cost_usd" not in calls:
                self._db.execute("ALTER TABLE calls ADD COLUMN cost_usd REAL")
            if "search_calls" not in calls:
                self._db.execute("ALTER TABLE calls ADD COLUMN search_calls INTEGER")
            if "usage_known" not in calls:  # 2F-3: 이전 줄은 사용량이 알려진 것으로 둔다(기본값 1)
                self._db.execute("ALTER TABLE calls ADD COLUMN usage_known INTEGER NOT NULL DEFAULT 1")
            if "status" not in calls:  # 2F-3: 이전 줄은 성공으로 둔다
                self._db.execute("ALTER TABLE calls ADD COLUMN status TEXT NOT NULL DEFAULT 'ok'")
            if "attempt" not in calls:
                self._db.execute("ALTER TABLE calls ADD COLUMN attempt INTEGER")
            if "reasoning_tokens" not in calls:  # 이전 줄과 값을 안 준 호출은 NULL(알 수 없음)
                self._db.execute("ALTER TABLE calls ADD COLUMN reasoning_tokens INTEGER")
            if "input_band" not in calls:
                self._db.execute("ALTER TABLE calls ADD COLUMN input_band TEXT")
            tool_cols = {r["name"] for r in self._db.execute("PRAGMA table_info(tool_calls)")}
            for column, ddl in (("approval_wait_sec", "REAL"), ("exec_sec", "REAL"), ("fail_reason", "TEXT")):
                if column not in tool_cols:  # 2F-14: 이전 줄은 비워 둔다(알 수 없음)
                    self._db.execute(f"ALTER TABLE tool_calls ADD COLUMN {column} {ddl}")

    @property
    def db(self) -> SharedDb:
        """같은 기록 파일을 쓰는 다른 표(이해 기록)를 위한 연결."""
        return self._db

    def close(self) -> None:
        self._db.close()

    def start_run(self, session_id: str) -> int:
        with self._db:
            cur = self._db.execute(
                "INSERT INTO runs (session_id, started_at) VALUES (?, ?)",
                (session_id, self._clock.time()),
            )
        return int(cur.lastrowid or 0)

    def last_run_status(self, session_id: str) -> str | None:
        """그 session_id의 마지막 실행 상태(실행이 없으면 None). 재시작 뒤 복원 안내가 쓴다(읽기만)."""
        row = self._db.execute("SELECT status FROM runs WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                               (session_id,)).fetchone()
        return str(row[0]) if row else None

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
        cost_usd: float | None = None,
        status: str = "ok",
        attempt: int | None = None,
    ) -> None:
        """호출 하나를 기록한다. 기록에 실패해도 요청 처리는 계속한다(그 호출은 사용량 합계에서 빠진다).

        status가 ok가 아니면 실패한 시도다. 그 줄에는 시각, 모델, 상태, 시도 번호만 의미가 있다."""
        try:
            with self._db:
                self._db.execute(
                    "INSERT INTO calls (run_id, session_id, conv_id, purpose, model, started_at,"
                    " latency_sec, input_tokens, output_tokens, cached_tokens, tool_calls, slow,"
                    " cost_usd, search_calls, usage_known, status, attempt, reasoning_tokens, input_band)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id, session_id, conv_id, purpose, model, started_at, latency_sec,
                        usage.input_tokens, usage.output_tokens, usage.cached_tokens,
                        tool_calls, int(slow), cost_usd, usage.search_calls,
                        # 입력 토큰이 없으면 환산 비용을 계산할 수 없다. 실패한 시도의 토큰은 보고값이 아니다
                        # 출력 토큰만 없으면 비용은 입력분만 들어간 하한이라 미집계로 함께 센다(점검 A 낮음 5-14)
                        int(status == "ok" and usage.input_tokens is not None and usage.output_tokens is not None),
                        status, attempt, usage.reasoning_tokens, input_band(usage.input_tokens),
                    ),
                )
        except Exception as exc:
            if status == "ok" or cost_usd is not None:  # 비용이 없는 실패한 시도는 합계에서 빠지는 것이 없다
                self.record_failures += 1
            self._log(f"사용량 기록 실패 {self.record_failures}회: {type(exc).__name__}: {exc}")

    def _log(self, line: str) -> None:
        if self.log is None:
            return
        try:
            self.log.write(redact(line) + "\n")
            self.log.flush()
        except Exception:
            pass

    def record_event(self, run_id: int, kind: str, detail: str = "") -> int:
        """kind: 'slow_call'(느림, 계속 진행 중) 또는 'time_limit'(멈춤, 코드가 끊음)을 따로 적는다."""
        with self._db:
            cur = self._db.execute(
                "INSERT INTO events (run_id, ts, kind, detail) VALUES (?,?,?,?)",
                (run_id, self._clock.time(), kind, redact(detail)),
            )
        return int(cur.lastrowid or 0)

    def note_event(self, run_id: int, kind: str, detail: str = "") -> int | None:
        """측정용 이벤트(종류와 번호만). 기록이 실패해도 원래 동작을 막지 않고 운영 로그에 한 줄만 남긴다."""
        try:
            return self.record_event(run_id, kind, detail)
        except Exception as exc:  # noqa: BLE001 - 측정 기록 때문에 명령·승인이 실패하면 안 된다
            self._log(f"이벤트 기록 실패({kind}): {type(exc).__name__}")
            return None

    def record_tool_call(self, *, run_id: int, name: str, args_hash: str, ok: bool, truncated: bool,
                         reread: bool, repeat_n: int, latency_sec: float, approval_wait_sec: float | None = None,
                         exec_sec: float | None = None, fail_reason: str | None = None) -> None:
        """latency_sec는 승인 대기를 포함한 전체 시간. 실패 이유는 코드만 남긴다(내용·old_text 본문은 남기지 않는다)."""
        with self._db:
            self._db.execute(
                "INSERT INTO tool_calls (run_id, name, args_hash, ok, truncated, reread, repeat_n,"
                " latency_sec, approval_wait_sec, exec_sec, fail_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, name, args_hash, int(ok), int(truncated), int(reread), repeat_n, latency_sec,
                 approval_wait_sec, exec_sec, fail_reason),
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
            " FROM calls WHERE run_id = ? AND purpose != 'supervisor'", (run_id,)).fetchone()  # 감독관은 작업 토큰 한도에 넣지 않는다
        return int(row["n"])

    def extra_cost_ratio(self, run_id: int) -> float | None:
        """부가 비용 비율 = (용도가 chat이 아닌 호출의 토큰) ÷ (chat 호출의 토큰). 분모가 0이면 None."""
        row = self._db.execute(
            "SELECT"
            " COALESCE(SUM(CASE WHEN purpose != 'chat' THEN COALESCE(input_tokens,0)+COALESCE(output_tokens,0) END),0) AS extra,"
            " COALESCE(SUM(CASE WHEN purpose = 'chat' THEN COALESCE(input_tokens,0)+COALESCE(output_tokens,0) END),0) AS base"
            " FROM calls WHERE run_id = ?", (run_id,)).fetchone()
        return None if row["base"] == 0 else row["extra"] / row["base"]

    def supervisor_usd_since(self, since_ts: float) -> float:
        """spend_usd_since 가운데 감독관(계획 검토) 몫."""
        row = self._db.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS s FROM calls WHERE started_at >= ? AND purpose = 'supervisor'",
            (since_ts,)).fetchone()
        return float(row["s"])

    def max_call_cost_since(self, since_ts: float) -> float:
        """since_ts 이후 기록된 호출 하나의 환산 비용 최댓값(없으면 0). 일일 예산 직렬화의 기준(2F-54 PR 5)."""
        row = self._db.execute("SELECT COALESCE(MAX(cost_usd), 0) AS m FROM calls WHERE started_at >= ?", (since_ts,)).fetchone()
        return float(row["m"])

    def spend_usd_since(self, since_ts: float) -> float:
        """since_ts 이후 호출마다 저장한 환산 비용의 합. 가격이 없는 호출은 더하지 않는다."""
        row = self._db.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS s FROM calls WHERE started_at >= ?",
            (since_ts,),
        ).fetchone()
        return float(row["s"])

    def unknown_usage_since(self, since_ts: float) -> int:
        """since_ts 이후 사용량을 알 수 없는 호출 수(합계에 못 들어가거나 출력분이 빠짐, 2F-3 '미집계')."""
        row = self._db.execute(
            "SELECT COUNT(*) AS n FROM calls WHERE started_at >= ? AND usage_known = 0 AND status = 'ok'",
            (since_ts,)).fetchone()
        return int(row["n"])

    def failed_attempts_since(self, since_ts: float) -> int:
        """since_ts 이후 실패한 시도 수(429, 서버 오류, 시간 초과 등). 미집계와 따로 센다."""
        row = self._db.execute(
            "SELECT COUNT(*) AS n FROM calls WHERE started_at >= ? AND status != 'ok'", (since_ts,)).fetchone()
        return int(row["n"])

    def spend_usd_for_run(self, run_id: int) -> float:
        """실행(run) 하나의 환산 비용 합(실패한 호출 포함). 예약 실행의 1회 비용 상한이 쓴다."""
        row = self._db.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS s FROM calls WHERE run_id = ?", (run_id,)).fetchone()
        return float(row["s"] or 0) if row is not None else 0.0

    def spend_usd_for_session(self, session_id: str) -> float:
        """세션 하나의 환산 비용 합(실패한 호출 포함). 예약 실행 기록의 cost_usd가 쓴다."""
        row = self._db.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS s FROM calls WHERE session_id = ?", (session_id,)).fetchone()
        return float(row["s"] or 0) if row is not None else 0.0

    def set_run_summary(self, run_id: int, summary: str) -> None:
        with self._db:
            self._db.execute("UPDATE runs SET summary = ? WHERE id = ?", (redact(summary), run_id))

    def run_reasoning_tokens(self, run_id: int) -> int | None:
        """실행의 추론 토큰 합. 성공한 호출 가운데 하나라도 값이 없으면 None(알 수 없음)."""
        row = self._db.execute(
            "SELECT COUNT(*) AS n, COUNT(reasoning_tokens) AS known, SUM(reasoning_tokens) AS total"
            " FROM calls WHERE run_id = ? AND status = 'ok'", (run_id,)).fetchone()
        return int(row["total"]) if row["n"] and row["known"] == row["n"] else None

    def run_long_input_cost_share(self, run_id: int) -> float | None:
        """실행 비용 가운데 입력 20만 토큰 이상 호출의 몫. 비용 기록이 없으면 None."""
        row = self._db.execute(
            "SELECT SUM(cost_usd) AS total, SUM(CASE WHEN input_tokens >= ? THEN cost_usd ELSE 0 END) AS long"
            " FROM calls WHERE run_id = ?", (LONG_INPUT_TOKENS, run_id)).fetchone()
        return float(row["long"]) / float(row["total"]) if row["total"] else None

    def notice_tally(self) -> dict[str, dict[str, int]]:
        """알림 종류별 발동 수와 반응 수(기록 전체)."""
        rows = self._db.execute(
            "SELECT kind, detail FROM events WHERE kind IN ('meta_notice', 'meta_reaction') ORDER BY id").fetchall()
        out: dict[str, dict[str, int]] = {}
        for row in rows:
            data = json.loads(row["detail"])
            column = "발동" if row["kind"] == "meta_notice" else data["result"]
            counts = out.setdefault(data["kind"], {})
            counts[column] = counts.get(column, 0) + 1
        return out

    # ---- 알림 카드와 표시(하네스 묶음 3)
    def notice_card(self, notice_id: int) -> dict[str, Any] | None:
        """알림 번호의 카드 기록: {run_id, ts, kind, buttons, signals}. 없으면 None."""
        row = self._db.execute(
            "SELECT run_id, ts, detail FROM events WHERE id = ? AND kind = 'meta_card'", (notice_id,)).fetchone()
        if row is None:
            return None
        return {**json.loads(row["detail"]), "run_id": int(row["run_id"]), "ts": float(row["ts"])}

    def set_notice_mark(self, notice_id: int, run_id: int, kind: str, mark: str) -> None:
        """알림 번호 하나에 한 건. 마지막 선택이 앞의 선택을 덮어쓴다."""
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO notice_marks (notice_id, run_id, kind, mark, ts) VALUES (?,?,?,?,?)",
                (notice_id, run_id, kind, mark, self._clock.time()))

    def notice_stats(self) -> dict[str, dict[str, int]]:
        """집계 화면: 알림 종류별 발동·반응함·무반응·확인 불가·오탐·실제 문제 수(기록 전체)."""
        out = self.notice_tally()
        for row in self._db.execute("SELECT kind, mark, COUNT(*) AS n FROM notice_marks GROUP BY kind, mark"):
            out.setdefault(row["kind"], {})[MARK_COLUMNS[row["mark"]]] = int(row["n"])
        return out

    # 읽기용 (시험과 보고서)
    def rows(self, table: str, **where: Any) -> list[dict[str, Any]]:
        if table not in {"runs", "calls", "events", "tool_calls", "failure_cases", "notice_marks"}:
            raise ValueError(table)
        clause = " AND ".join(f"{k} = ?" for k in where) or "1"
        order = "notice_id" if table == "notice_marks" else "id"
        cur = self._db.execute(f"SELECT * FROM {table} WHERE {clause} ORDER BY {order}", tuple(where.values()))
        return [dict(r) for r in cur.fetchall()]
