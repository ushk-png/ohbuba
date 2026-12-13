from __future__ import annotations

import sqlite3

import pytest

from fakes import make_rig
from ohbuba.commands import handle_command
from ohbuba.models.base import Usage
from ohbuba.models.fake import text_response, tool_response
from ohbuba.observe import Observer


def test_migration_adds_cost_column_to_old_calls(tmp_path, clock):
    db = tmp_path / "old-calls.db"
    con = sqlite3.connect(db)
    con.executescript(
        "CREATE TABLE runs (id INTEGER PRIMARY KEY, session_id TEXT, started_at REAL, ended_at REAL, status TEXT);"
        "CREATE TABLE calls (id INTEGER PRIMARY KEY, run_id INTEGER, session_id TEXT, conv_id TEXT,"
        " purpose TEXT, model TEXT, started_at REAL, latency_sec REAL, input_tokens INTEGER,"
        " output_tokens INTEGER, cached_tokens INTEGER, tool_calls INTEGER, slow INTEGER);"
    )
    con.commit()
    con.close()
    obs = Observer(db, clock)
    cols = {r["name"] for r in obs._db.execute("PRAGMA table_info(calls)")}
    assert "cost_usd" in cols
    obs.close()


def test_migration_adds_columns_to_step1_database(tmp_path, clock):
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.executescript(
        "CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,"
        " started_at REAL NOT NULL, ended_at REAL, status TEXT);"
        "INSERT INTO runs (session_id, started_at) VALUES ('old', 1.0);"
    )
    con.commit()
    con.close()
    obs = Observer(db, clock)  # 이전 단계의 DB를 그대로 열어도 깨지지 않는다
    cols = {r["name"] for r in obs._db.execute("PRAGMA table_info(runs)")}
    assert {"success", "user_fixes", "redos"} <= cols
    assert obs.rows("runs")[0]["session_id"] == "old"
    obs.close()
    Observer(db, clock).close()  # 두 번 열어도 괜찮다(멱등)


@pytest.fixture
def obs(tmp_path, clock):
    o = Observer(tmp_path / "o.db", clock)
    yield o
    o.close()


def _call(obs, run_id, purpose, i, o):
    obs.record_call(run_id=run_id, session_id="s", conv_id="s", purpose=purpose, model="m", started_at=1.0,
                    latency_sec=0.1, usage=Usage(i, o, 0), tool_calls=0, slow=False)


def test_extra_cost_ratio_is_non_chat_over_chat(obs):
    run = obs.start_run("s")
    _call(obs, run, "chat", 800, 200)
    _call(obs, run, "chat", 1000, 0)
    _call(obs, run, "retry", 400, 100)
    assert obs.extra_cost_ratio(run) == pytest.approx(500 / 2000)


def test_extra_cost_ratio_none_without_chat_calls(obs):
    run = obs.start_run("s")
    assert obs.extra_cost_ratio(run) is None


def test_user_fix_counts_and_saves_failure_case(obs):
    run = obs.start_run("s")
    obs.add_user_fix(run, "단어 수가 0으로 나옴", "빈 문자열에서도 0을 돌려주는지 확인")
    obs.add_user_fix(run, "공백이 둘이면 틀림", "공백 여러 개 입력 검사")
    obs.add_redo(run)
    obs.set_success(run, True)
    row = obs.rows("runs")[0]
    assert (row["user_fixes"], row["redos"], row["success"]) == (2, 1, 1)
    assert len(obs.rows("failure_cases")) == 2


def test_spend_sums_costs_stored_on_each_call(obs):
    run = obs.start_run("s")
    _call(obs, run, "chat", 1_000, 50)
    assert obs.rows("calls")[0]["cost_usd"] is None
    assert obs.spend_usd_since(0) == 0
    obs.record_call(
        run_id=run, session_id="s", conv_id="s", purpose="chat", model="m", started_at=2.0,
        latency_sec=0.1, usage=Usage(1_000, 50, 400), tool_calls=0, slow=False, cost_usd=0.0017,
    )
    obs.record_call(
        run_id=run, session_id="s", conv_id="s", purpose="chat", model="m", started_at=3.0,
        latency_sec=0.1, usage=Usage(200_000, 0, 0), tool_calls=0, slow=False, cost_usd=0.8,
    )
    assert obs.spend_usd_since(0) == pytest.approx(0.0017 + 0.8)
    assert obs.spend_usd_since(3.0) == pytest.approx(0.8)


def test_tool_calls_do_not_store_arguments(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("files_search", {"pattern": "비밀문구"})), text_response("끝")])
    try:
        rig.kernel.handle("안녕")
        row = rig.observer.rows("tool_calls")[0]
        assert row["name"] == "files_search" and "비밀문구" not in str(dict(row))
    finally:
        rig.audit.close()
        rig.ledger.close()
        rig.observer.close()


@pytest.fixture
def rig(tmp_path):
    r = make_rig(tmp_path, [text_response("답")])
    yield r
    r.audit.close()
    r.ledger.close()
    r.observer.close()


def cmd(rig, line):
    return handle_command(line, rig.kernel, rig.observer)


def test_non_command_returns_none(rig):
    assert cmd(rig, "그냥 말") is None


def test_eval_fix_redo_commands_update_last_run(rig):
    rig.kernel.handle("안녕")
    assert "성공" in cmd(rig, "/평가 성공")
    assert "저장" in cmd(rig, "/고침 결과가 틀림 => 같은 입력으로 다시 검사")
    assert "올렸습니다" in cmd(rig, "/재요청")
    row = rig.observer.rows("runs")[0]
    assert (row["success"], row["user_fixes"], row["redos"]) == (1, 1, 1)
    assert "사용법" in cmd(rig, "/평가 모르겠음")
    assert "사용법" in cmd(rig, "/고침 화살표가 없음")


def test_commands_without_a_run_say_so(rig):
    assert "아직 없습니다" in cmd(rig, "/평가 성공")
    assert "아직 없습니다" in cmd(rig, "/재요청")


def test_instruction_command_add_confirm_cancel(rig):
    assert "추가" in cmd(rig, "/지시 한국어로 답해")
    assert "한국어로 답해" in cmd(rig, "/지시")
    pending = rig.ledger.record_instruction("의심 지시", "지어낸 구절입니다", [])
    assert "미확인" in cmd(rig, "/지시")
    assert "확정" in cmd(rig, f"/지시 확정 {pending.id}")
    assert "취소" in cmd(rig, f"/지시 취소 {pending.id}")
    assert "없습니다" in cmd(rig, "/지시 확정 999")


def test_user_instruction_appears_in_tail_of_next_call(rig):
    cmd(rig, "/지시 결과는 표로")
    rig.kernel.handle("안녕")
    assert "유효한 지시: 결과는 표로" in rig.model.requests[0].messages[-1]["content"]


def test_status_command_and_unknown_command(rig):
    rig.kernel.handle("안녕")
    assert "목표: 안녕" in cmd(rig, "/상태")
    assert "알 수 없는 명령" in cmd(rig, "/없는명령")
