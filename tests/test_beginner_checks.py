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
    assert any("coding comment" in m for m in check_messages(rig))  # 대화 1은 린트에 걸린다
    before = len(check_messages(rig))
    rig.kernel.new_conversation()
    rig.kernel.handle("성적 평균 계산해 줘")
    later = check_messages(rig)[before:]
    assert not any("make_ppt" in m or "coding comment" in m for m in later)
    assert rig.sink.responses[-1].outcome == "answer"


def test_a1_lint_still_catches_file_made_in_the_same_run(tmp_path, monkeypatch):
    rig, _ = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("ok.py", "y = 2\n")),
        text_response("만들었습니다"),
        tool_response(create("bad.py", LINT_BAD)),
        *[text_response("또 만들었습니다")] * 6,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("파일 만들어 줘")
    rig.kernel.handle("하나 더 만들어 줘")
    assert any("bad.py" in m and "coding comment" in m for m in check_messages(rig))
