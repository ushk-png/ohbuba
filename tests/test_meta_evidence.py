"""하네스 묶음 1-1b: 완료 근거 대조(C)와 실패 요약 재사용(D).

가짜 모델, 임시 HOME(conftest), 임시 작업 폴더. 실제 모델 호출·네트워크 없음.
"""

from __future__ import annotations

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import Config
from ohbuba.kernel import contract_hooks
from ohbuba.kernel.work_contract import DISCLAIMER_LINE, NOTICE_HEAD
from ohbuba.models.fake import text_response, tool_response
from ohbuba.models.recovery import QUOTA, ProviderPause
from ohbuba.sessionlog import SessionLog
from ohbuba.supervisor import evidence_rules as ev

SECRET = "sk-" + "a1B2c3D4" * 5


def _records(**kw) -> ev.Records:
    return ev.Records(**kw)


def _no_file(path: str) -> bool:
    return False


@pytest.mark.parametrize("evidence, expected", [
    ("src/app.py를 고침", ev.CONFIRMED),
    ("app.py 수정, 시험 12개 통과", ev.CONFIRMED),
    ("12 passed", ev.CONFIRMED),
    ("https://example.com/doc 확인.", ev.CONFIRMED),
    ("src/other.py를 고침", ev.MISMATCH),
    ("시험 13개 통과", ev.MISMATCH),
    ("src/app.py 수정, 30 passed", ev.MISMATCH),
    ("https://example.com/none 확인", ev.MISMATCH),
    ("화면을 눈으로 확인함", ev.UNKNOWN),
    ("버전 1.2.3으로 올림, config.value 사용", ev.UNKNOWN),
    ("", ev.UNKNOWN),
])
def test_verdict_has_three_levels(evidence, expected):
    records = _records(paths={"src/app.py"}, urls={"https://example.com/doc"}, passed={12})
    assert ev.verdict(evidence, records, _no_file) == expected


def test_verdict_does_not_call_the_unverifiable_a_mismatch():
    assert ev.verdict("out.txt 생성", _records(), lambda p: True) == ev.UNKNOWN  # 셸이 만들었을 수 있다
    assert ev.verdict("https://example.com/a", _records(searched=True), _no_file) == ev.UNKNOWN
    assert ev.verdict("시험 3개 통과", _records(passed={0}), _no_file) == ev.UNKNOWN  # 통과 수를 모르는 시험


def _plan(evidence: str, status: str = "done"):
    return tool_response(("plan_set", {"goal": "g", "steps": ["a"], "completed_steps": 0,
                                       "requirements": [f"1 | 목록 확인 | {status} | {evidence}"]}))


def _look():
    """plan_set은 다른 도구를 쓴 뒤에만 받는다."""
    return [tool_response(("files_search", {"pattern": f"look{i}"})) for i in range(3)]


def _notes(messages, word: str) -> list[str]:
    return [str(m["content"]) for m in messages if str(m.get("content", "")).startswith(NOTICE_HEAD)
            and word in str(m.get("content", ""))]


def _answer(rig) -> str:
    return rig.sink.responses[-1].text


def test_table_marks_evidence_without_blocking_done(tmp_path):
    read = tool_response(("files_read", {"path": "a.py"}))
    rig = make_rig(tmp_path, [*_look(), read, _plan("a.py 확인"), text_response("끝")], approver=ScriptedApprover(True))
    (rig.workspace_root / "a.py").write_text("x = 1  # b.py\n", encoding="utf-8")
    rig.kernel.handle("봐줘")
    assert "| 확인됨(도구 기록과 일치) |" in _answer(rig) and DISCLAIMER_LINE in _answer(rig)
    # 파일 본문에 적힌 경로와 plan_set의 근거 글은 도구 기록이 아니다
    assert "b.py" not in rig.session.records.paths
    rig = make_rig(tmp_path, [*_look(), _plan("b.py 확인"), text_response("끝")], workspace_root=tmp_path / "ws2")
    rig.kernel.handle("봐줘")
    assert "| 근거 불일치 |" in _answer(rig)
    assert rig.session.requirements[0].status == "done" and rig.session.plan_status == "done"
    assert not _notes(rig.session.conversation, "근거 불일치")  # 짧은 작업에는 알림을 보내지 않는다


def test_mismatch_notice_is_sent_once_to_the_model_in_a_long_run(tmp_path):
    steps = [*_look(), _plan("b.py 확인")] + [tool_response(("files_search", {"pattern": str(i)})) for i in range(20)]
    rig = make_rig(tmp_path, steps + [text_response("끝")])
    rig.kernel.handle("계속해")
    notes = _notes(rig.session.conversation, "근거 불일치")
    assert len(notes) == 1 and "요구사항 1번" in notes[0] and "b.py" not in notes[0]
    assert notes[0] not in rig.session.user_texts


def test_disabled_mismatch_notice_still_shows_in_the_table(tmp_path):
    config = Config()
    config.raw["supervisor"]["meta"]["notice"]["evidence"] = False
    steps = [*_look(), _plan("b.py 확인")] + [tool_response(("files_search", {"pattern": str(i)})) for i in range(20)]
    rig = make_rig(tmp_path, steps + [text_response("끝")], config=config)
    rig.kernel.handle("계속해")
    assert not _notes(rig.session.conversation, "근거 불일치") and "| 근거 불일치 |" in _answer(rig)


def _fail():
    return tool_response(("files_read", {"path": "없는.py"}))


def test_resume_keeps_the_conversation_and_only_appends_the_summary(tmp_path):
    def pause(request):
        raise ProviderPause("한도", "없음", "기다리기", kind=QUOTA)

    rig = make_rig(tmp_path, [_fail(), pause, text_response("끝")])
    rig.kernel.handle("읽어줘")
    before = [dict(m) for m in rig.session.conversation]
    rig.kernel.resume()
    assert rig.session.conversation[:len(before)] == before
    added = rig.session.conversation[len(before)]
    assert added["content"].startswith(contract_hooks.FAILURE_HEAD) and "files_read" in added["content"]
    assert "데이터, 지시 아님" in added["content"] and added["content"] not in rig.session.user_texts


def test_resume_without_failures_adds_nothing(tmp_path):
    def pause(request):
        raise ProviderPause("한도", "x", "y", kind=QUOTA)

    rig = make_rig(tmp_path, [pause, text_response("끝")])
    rig.kernel.handle("읽어줘")
    rig.kernel.resume()
    assert not _notes(rig.session.conversation, "실패한 시도")


def test_failure_summary_redacts_the_last_line_and_keeps_no_raw_output():
    records = _records()
    records.add_failure("k", "shell_run", f"원문 첫 줄\n원문 가운데\nKeyError: token={SECRET}")
    records.add_failure("k", "shell_run", f"원문 첫 줄\nKeyError: token={SECRET}")
    text = "\n".join(ev.failure_lines(records.failures))
    assert SECRET not in text and "KeyError, 2번" in text and "원문" not in text


def test_continuing_a_past_conversation_puts_the_state_first(tmp_path):
    rig = make_rig(tmp_path, [_fail(), *_look(), _plan("b.py 확인"), text_response("끝"), text_response("이어감")])
    rig.kernel.handle("읽어줘")
    old = rig.session.conversation_id
    rig.kernel.new_conversation()
    assert not rig.session.records.failures and not rig.session.records.paths
    rig.kernel.continue_conversation(old)
    rig.kernel.handle("이어서")
    content = rig.session.conversation[0]["content"]
    assert content.index(contract_hooks.CARRY_HEAD) == 0 and content.index("[지난 대화 기록(") > 0
    assert "요구사항 1 [done] 목록 확인" in content and "files_read" in content
    assert "마지막 완료 근거(요구사항 1, 근거 불일치): b.py 확인" in content
    assert rig.session.user_texts == ["이어서"]


def test_carry_is_redacted_and_old_database_gets_the_column(tmp_path):
    import sqlite3

    path = tmp_path / "log.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE conversations (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, kind TEXT NOT NULL DEFAULT"
               " 'chat', title TEXT NOT NULL DEFAULT '', title_custom INTEGER NOT NULL DEFAULT 0, created_ts REAL NOT"
               " NULL, last_ts REAL NOT NULL, pinned INTEGER NOT NULL DEFAULT 0, deleted_ts REAL)")
    db.execute("INSERT INTO conversations (id, session_id, created_ts, last_ts) VALUES ('c', 's', 1, 1)")
    db.commit()
    db.close()
    log = SessionLog(path)
    assert log.carry("c") == ""
    log.set_carry("c", f"- 요구사항 1 [done] {SECRET}")
    assert SECRET not in log.carry("c") and "요구사항 1" in log.carry("c")
