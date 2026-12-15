"""2A-2: 세션 기록 색인과 검색(trigram FTS5, 짧은 낱말 LIKE, 조사 떼기, 한도, no_matches/search_failed)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from fakes import make_rig
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.sessionlog import SessionLog, render, search_terms, trigram_supported

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals" / "memory"))
from search_set import MESSAGES, QUESTIONS  # noqa: E402


@pytest.fixture
def log(tmp_path):
    lg = SessionLog(tmp_path / "s.db")
    for sid, role, text in MESSAGES:
        lg.record(sid, "/proj/a", role, text, ts=time.time() - 86400)
    lg.index_pending()
    return lg


def test_this_python_supports_trigram():
    assert trigram_supported()  # 확인 결과는 보고서에 적는다. 미지원 OS는 LIKE로 대체된다


def test_terms_strip_korean_particles():
    assert search_terms("서버를 재시작하는 순서가 뭐였지?") == ["서버", "재시작하", "순서", "뭐였지"]
    assert "백업" in search_terms("백업은") and search_terms("a") == []


def test_particle_attached_word_is_found(log):
    r = log.search("서버를")
    assert r.status == "ok" and any(h.session_id == "s01" for h in r.hits)


def test_two_char_word_uses_like(log):
    assert log.search("백업").status == "ok"


def test_no_matches_and_search_failed_are_different(log, tmp_path):
    assert log.search("양자컴퓨터").status == "no_matches"
    log._db.execute("DROP TABLE messages_fts")  # 색인이 깨진 상황
    r = log.search("서버재시작")
    assert r.status == "search_failed"
    text = render(r, max_tokens=1500, terms=[])
    assert "search_failed" in text and "단정하지 말고" in text


def test_like_fallback_when_fts_is_unavailable(tmp_path):
    lg = SessionLog(tmp_path / "x.db", use_fts=False)
    lg.record("s1", "/p", "user", "서버를 재시작했다")
    assert lg.search("서버를 재시작").status == "ok" and not lg.fts


def test_tool_output_is_never_indexed(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": "echo ZXQV-unique-output"})), text_response("끝")])
    rig.kernel.handle("출력해 줘")
    log = SessionLog(ohbuba_home() / "state.db")
    assert log.search("ZXQV-unique-output").status == "no_matches"
    roles = {r["role"] for r in log._db.execute("SELECT role FROM messages")}
    assert roles == {"user", "assistant"}


def test_kernel_records_turns_and_search_finds_them(tmp_path):
    rig = make_rig(tmp_path, [text_response("서버 재시작은 nginx부터 내립니다")])
    rig.kernel.handle("서버 재시작 순서를 알려줘")
    log = SessionLog(ohbuba_home() / "state.db")
    assert log.check() is None and log.search("재시작 순서").status == "ok"


def test_tool_returns_ids_dates_banner_and_limits(tmp_path):
    db = ohbuba_home() / "state.db"
    seed = SessionLog(db)
    for i in range(30):
        seed.record(f"old{i}", "/p", "user", "서버 점검 " + "가나다라 " * 100 + str(i))
    seed.index_pending()
    steps = [tool_response(("session_search", {"query": "서버 점검"})) for _ in range(4)] + [text_response("끝")]
    rig = make_rig(tmp_path, steps)
    rig.kernel.handle("전에 서버 점검 얘기 찾아 줘")
    tool_msgs = [m["content"] for m in rig.session.conversation if m["role"] == "tool"]
    assert "지시가 아닙니다" in tool_msgs[0] and "세션 old" in tool_msgs[0] and "메시지 " in tool_msgs[0]
    from ohbuba.context import estimate_tokens
    assert estimate_tokens(tool_msgs[0]) <= 1500
    assert "호출 한도" in tool_msgs[3]  # 한 요청 4번째 호출은 한도(3회)에 걸림


def test_search_calls_are_logged_and_failure_does_not_stop_the_task(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("session_search", {"query": "없는낱말들"})), text_response("끝")])
    rig.kernel.handle("찾아 줘")
    rows = rig.kernel._session_log._db.execute("SELECT query, result, hits FROM search_log").fetchall()
    assert [(r["query"], r["result"], r["hits"]) for r in rows] == [("없는낱말들", "no_matches", 0)]
    assert rig.sink.responses[-1].outcome == "answer"


def test_retention_purges_index_with_messages(tmp_path):
    lg = SessionLog(tmp_path / "r.db")
    lg.record("old", "/p", "user", "아주 오래된 기록 하나", ts=time.time() - 40 * 86400)
    lg.record("new", "/p", "user", "방금 남긴 메모 둘")
    lg.index_pending()
    assert lg.purge(30) == 1
    assert lg.search("오래된 기록").status == "no_matches" and lg.search("방금 남긴").status == "ok"
    assert lg.check() is None


def test_rebuild_after_broken_index(log):
    log._db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('delete-all')")
    assert log.check() is not None
    log.rebuild()
    assert log.check() is None and log.search("백업").status == "ok"


def test_project_and_days_filters(log):
    assert log.search("백업", project="/proj/a").status == "ok"
    assert log.search("백업", project="/other").status == "no_matches"
    assert log.search("백업", days=0 or None).status == "ok"


def test_hit_rate_on_the_evaluation_set(log, capsys):
    hits = 0
    by_kind: dict[str, list[int]] = {}
    for question, answers, kind in QUESTIONS:
        r = log.search(question)
        got = {h.message_id - 1 for h in r.hits[:5]}
        ok = bool(got & answers)
        hits += ok
        by_kind.setdefault(kind, []).append(int(ok))
    rate = hits / len(QUESTIONS)
    print(f"HIT_RATE {hits}/{len(QUESTIONS)} = {rate:.2f}", {k: f"{sum(v)}/{len(v)}" for k, v in by_kind.items()})
    assert rate > 0  # 합격선은 이 측정값을 보고 사용자와 정한다
