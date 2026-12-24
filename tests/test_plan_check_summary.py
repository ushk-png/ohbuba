"""2F-44 B2: scripts/plan_check_summary.py. 임시 폴더의 가짜 state.db만 쓴다(실제 홈에는 실행하지 않는다)."""
from __future__ import annotations

import io
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import plan_check_summary as pcs  # noqa: E402

SCHEMA = """
CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, started_at REAL, ended_at REAL, status TEXT);
CREATE TABLE calls (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, session_id TEXT, purpose TEXT, started_at REAL, cost_usd REAL);
CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, ts REAL, kind TEXT, detail TEXT NOT NULL DEFAULT '');
"""


def ts(day: str) -> float:
    return datetime.strptime(day, "%Y-%m-%d").timestamp() + 3600


def make_db(path: Path, events=(), calls=()) -> Path:
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO events (run_id, ts, kind, detail) VALUES (1,?,?,?)", events)
    con.executemany("INSERT INTO calls (run_id, session_id, purpose, started_at, cost_usd) VALUES (1,'s',?,?,?)", calls)
    con.commit()
    con.close()
    return path


EVENTS = [
    (ts("2026-12-01"), "plan_check_started", "reqs=5,url=0,path=0,email=0,code=1"),
    (ts("2026-12-01"), "plan_check_done", "n=3,dropped=1,shown=2,in=2000,out=900,sec=8.0,usd=0.0300,hidden_numbered=1,hidden_wording=0,hidden=0"),
    (ts("2026-12-03"), "plan_check_done", "n=2,dropped=0,shown=0,in=1500,out=500,sec=5.0,usd=0.0200,hidden_numbered=2,hidden_wording=1,hidden=1"),
    (ts("2026-12-03"), "plan_check_skipped", "below_threshold"),
    (ts("2026-12-04"), "plan_check_skipped", "below_threshold"),
    (ts("2026-12-04"), "plan_check_skipped", "no_requirements"),
    (ts("2026-12-05"), "plan_check_failed", "input_command"),
    (ts("2026-12-05"), "plan_check_failed", "ReadTimeout"),
    (ts("2026-12-05"), "plan_check_notice", "n=2,reqs="),
    (ts("2026-12-05"), "slow_call", "chat 40.0"),  # 계획 검토 기록이 아니다
    (ts("2026-12-03"), "reread_detected", "n=2,tokens=1200,ext=py,compacted=no"),
    (ts("2026-12-05"), "reread_detected", "n=3,tokens=300,ext=md,compacted=unknown"),
]
CALLS = [("supervisor", ts("2026-12-01"), 0.03), ("supervisor", ts("2026-12-03"), 0.02), ("chat", ts("2026-12-01"), 1.5)]


def run(args):
    out = io.StringIO()
    code = pcs.main([str(a) for a in args], out)
    return code, out.getvalue()


def test_summary_counts_are_right(tmp_path):
    db = make_db(tmp_path / "state.db", EVENTS, CALLS)
    result = pcs.summarize(db)
    assert (result["done"], result["done_with_shown"], result["shown"]) == (2, 1, 2)
    assert (result["hidden_numbered"], result["hidden_wording"], result["hidden"], result["dropped"]) == (3, 1, 1, 1)
    assert result["skipped"] == {"below_threshold": 2, "no_requirements": 1}
    assert result["failed"] == {"input_command": 1, "ReadTimeout": 1}
    assert (result["rereads"], result["reread_tokens"]) == (2, 1500)
    assert result["calls"] == 2 and result["usd"] == pytest.approx(0.05)  # 감독관 호출만(chat 제외)
    code, text = run([db])
    assert code == 0 and "2026-12-01 ~ 2026-12-05" in text and "2회, 그중 경고가 보인 횟수(shown>0): 1회" in text
    assert "below_threshold 2, no_requirements 1" in text and "$0.0500" in text and "청구액이 아닙니다" in text


def test_since_filter_keeps_only_later_rows(tmp_path):
    db = make_db(tmp_path / "state.db", EVENTS, CALLS)
    code, text = run([db, "--since", "2026-12-03"])
    assert code == 0 and "1회, 그중 경고가 보인 횟수(shown>0): 0회" in text and "$0.0200" in text and "2026-12-03 ~ 2026-12-05" in text
    assert "재읽기(reread_detected): 2회, 추정 토큰 합계 1500" in text
    assert pcs.summarize(db, pcs.since_ts("2026-12-31"))["done"] == 0


def test_empty_and_unrelated_databases(tmp_path):
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()  # 표가 하나도 없는 DB
    code, text = run([empty])
    assert code == 0 and "0회" in text and "건너뜀(plan_check_skipped) 이유별: 없음" in text and "$0.0000" in text and "- ~ -" in text
    other = make_db(tmp_path / "other.db", [(ts("2026-12-01"), "slow_call", "x")], [("chat", ts("2026-12-01"), 1.0)])  # 해당 줄이 없는 DB
    code, text = run([other])
    assert code == 0 and "감독관 호출: 0회" in text and "기간: - ~ -" in text


def test_database_is_opened_read_only_and_never_created_or_changed(tmp_path):
    db = make_db(tmp_path / "state.db", EVENTS, CALLS)
    before = db.read_bytes()
    run([db])
    assert db.read_bytes() == before  # 바뀌지 않았다
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    with pytest.raises(sqlite3.OperationalError):  # 같은 방식으로 연 연결은 쓰기가 실패한다
        con.execute("INSERT INTO events (run_id, ts, kind) VALUES (1, 0, 'x')")
    con.close()
    missing = tmp_path / "none.db"
    code, text = run([missing])
    assert code == 2 and not missing.exists() and "찾지 못했습니다" in text  # 없으면 만들지 않는다


def test_bad_arguments_and_unreadable_file(tmp_path):
    db = make_db(tmp_path / "state.db")
    assert run([db, "--since", "12/01"])[0] == 2
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database" * 50)
    code, text = run([junk])
    assert code == 2 and "읽지 못했습니다" in text


def test_output_has_no_request_text_or_paths(tmp_path):
    secret = "/Users/someone/private/notes.md 와 owner@example.invalid"
    db = make_db(tmp_path / "state.db", [*EVENTS, (ts("2026-12-02"), "plan_check_failed", secret)], CALLS)
    _code, text = run([db])
    assert "someone" not in text and "owner@" not in text
    assert "기타 1" in text  # 이유 코드로 읽을 수 없는 줄은 내용을 버리고 "기타"로만 센다
    assert "Users" not in text and "notes" not in text
