"""묶음 A(엔진·검사·답 문장): 초보자 시험에서 나온 문제의 재현 시험."""

from __future__ import annotations

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.checks.runtime import BoundChecks
from ohbuba.models.fake import text_response, tool_response

LINT_BAD = "# -*- coding: utf-8 -*-\nx = 1\n"  # ruff UP009


def create(path, text):
    return ("files_edit", {"path": path, "start_line": 1, "end_line": 0, "old_text": "", "new_text": text})


def coder_rig(tmp_path, monkeypatch, steps, files, approver=None):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", files)
    approver = approver or ScriptedApprover(True)
    rig = make_rig(tmp_path, steps, workspace_root=repo, approver=approver)
    rig.session.profile = "coder"
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 60, approver).as_list()
    return rig, approver


def check_messages(rig):
    """완료 검사에 걸려 모델에게 돌아간 메시지와, 검사 실패로 끝난 답."""
    msgs = [str(m["content"]) for m in rig.session.conversation
            if m["role"] == "user" and str(m["content"]).startswith("[완료 검사 실패]")]
    return msgs + [r.text for r in rig.sink.responses if r.outcome == "error"]


def retry_messages(rig):
    return [str(m["content"]) for m in rig.session.conversation
            if m["role"] == "user" and str(m["content"]).startswith("[완료 검사 실패]")]


# ---------------------------------------------------------------- A1
def test_a1_new_conversation_is_not_checked_against_previous_conversation_files(tmp_path, monkeypatch):
    rig, _ = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("make_ppt.py", LINT_BAD)),
        *[text_response("PPT를 만들었습니다")] * 6,
        tool_response(create("grades.py", "scores = [90, 80]\nprint(sum(scores) / len(scores))\n")),
        *[text_response("평균을 계산했습니다")] * 3,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("PPT 만들어 줘")
    assert "make_ppt.py" in rig.sink.responses[0].text and "스타일 지적" in rig.sink.responses[0].text  # 대화 1은 린트에 걸린다
    rig.kernel.new_conversation()
    rig.kernel.handle("성적 평균 계산해 줘")
    reply = rig.sink.responses[-1]
    assert reply.outcome == "answer"
    assert "make_ppt" not in reply.text and "UP009" not in reply.text  # 대화 2의 검사·참고에 대화 1의 파일이 없다
    assert not any("make_ppt" in m for m in check_messages(rig))


def test_a1_lint_still_catches_file_made_in_the_same_run(tmp_path, monkeypatch):
    rig, _ = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("ok.py", "y = 2\n")),
        text_response("만들었습니다"),
        tool_response(create("bad.py", LINT_BAD)),
        *[text_response("또 만들었습니다")] * 6,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("파일 만들어 줘")
    rig.kernel.handle("하나 더 만들어 줘")
    reply = rig.sink.responses[-1]
    assert reply.outcome == "answer" and "스타일 지적" in reply.text and "bad.py" in reply.text  # 같은 실행의 린트는 여전히 적발


# ---------------------------------------------------------------- A2
def _raw_fragments(text):
    return [frag for frag in ("{}", "406", "-->", "help:", "Found 1 error") if frag in text]


def test_a2_lint_only_finding_is_a_note_and_answer_is_delivered(tmp_path, monkeypatch):
    rig, _ = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("make_ppt.py", LINT_BAD)),
        *[text_response("PPT 스크립트를 만들었습니다")] * 6,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("PPT 만들어 줘")
    reply = rig.sink.responses[0]
    assert reply.outcome == "answer"
    assert "PPT 스크립트를 만들었습니다" in reply.text
    assert "검사 실패" not in reply.text
    notes = [line for line in reply.text.splitlines() if "스타일" in line]
    assert len(notes) == 1 and "1건" in notes[0] and "UP009" in notes[0] and "make_ppt.py" in notes[0]
    assert not _raw_fragments(reply.text)


def test_a2_syntax_error_is_still_a_failure_with_plain_message(tmp_path, monkeypatch):
    rig, _ = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("broken.py", 'x = "abc\n')),
        *[text_response("만들었습니다")] * 6,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("파일 만들어 줘")
    reply = rig.sink.responses[0]
    assert reply.outcome == "error" and "검사 실패" in reply.text
    assert "문법 오류" in reply.text and "broken.py" in reply.text
    assert not _raw_fragments(reply.text)


def test_a2_failing_tests_are_still_a_failure_with_plain_message(tmp_path, monkeypatch):
    rig, approver = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("calc.py", "def add(a, b):\n    return a - b\n")),
        *[text_response("만들었습니다")] * 6,
    ], {"app.py": "value = 1\n",
        "tests/test_calc.py": "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"})
    rig.kernel.handle("덧셈 함수 만들어 줘")
    reply = rig.sink.responses[0]
    assert reply.outcome == "error" and "검사 실패" in reply.text
    assert "테스트" in reply.text and "실패" in reply.text
    assert not _raw_fragments(reply.text)
