"""실제 어부바 시험(대학생 시나리오)에서 나온 문제의 수정 확인."""

from __future__ import annotations

import pytest

from fakes import make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.attachments import extract, store
from ohbuba.attachments.errors import AttachmentError
from ohbuba.checks.runtime import BoundChecks
from ohbuba.gateway.web.markdown import to_html
from ohbuba.models.fake import text_response, tool_response


def _repo(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    return make_repo(tmp_path / "repo", {"src/app.py": "value = 1\n", "tests/test_app.py": "def test_ok():\n    assert True\n"})


def test_latex_is_shown_as_readable_text():
    out = to_html("확률 \\(1-\\sum_{k=51}^{100} \\frac{1}{k}\\) 와\n\\[\nx^{2} \\cdot \\sqrt{y}\n\\]")
    assert "\\frac" not in out and "\\(" not in out and "\\[" not in out
    assert "(1)/(k)" in out and "<sup>100</sup>" in out and "<sub>k=51</sub>" in out and "x<sup>2</sup>" in out and "√(y)" in out


def test_math_does_not_touch_code_blocks_and_stays_escaped():
    out = to_html("```python\nprint('\\\\frac')\n```\n\\(<script>alert(1)</script>\\)")
    assert "\\\\frac" in out and "<script>" not in out and "&lt;script&gt;" in out


def test_code_is_highlighted_without_losing_or_unescaping_text():
    out = to_html('```python\ndef f(x):\n    return "<b>" # 주석\n```')
    assert 'class="tk-k"' in out and 'class="tk-s"' in out and 'class="tk-c"' in out
    assert "<b>" not in out and "&lt;b&gt;" in out


def test_cp949_text_attachment_is_decoded():
    text, _ = extract.text_file("안녕하세요 학생입니다".encode("cp949"))
    assert text == "안녕하세요 학생입니다"
    text, _ = extract.text_file("안녕".encode())
    assert text == "안녕"


def test_rejected_format_says_what_to_do(tmp_path):
    assert "xlsx" in store._FORMAT_HINTS["csv"] and "pdf" in store._FORMAT_HINTS["hwp"]
    assert all(hint for hint in store._FORMAT_HINTS.values())
    with pytest.raises(AttachmentError):
        extract.text_file(b"\x00\x01")


def test_document_only_change_does_not_ask_for_repo_tests(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch)
    rig = make_rig(
        tmp_path,
        [
            tool_response(("files_edit", {"path": "notes/a.md", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "# 메모\n"})),
            text_response("메모를 만들었습니다"),
        ],
        workspace_root=repo,
    )
    asked = []

    class Approver:
        approval_mode = "high_only"

        def ask(self, card):
            asked.append(card.title)
            return False

    rig.kernel.completion_checks = BoundChecks(rig.ledger, 60, approver=Approver()).as_list()
    rig.kernel.handle("메모 파일을 만들어줘")
    assert "변경 패치" in rig.sink.responses[-1].text  # 파일은 실제로 만들어졌다
    assert not any("테스트 명령" in title for title in asked)


def test_code_answer_keeps_the_models_own_explanation(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch)
    rig = make_rig(
        tmp_path,
        [
            tool_response(("files_edit", {"path": "src/app.py", "start_line": 1, "end_line": 1, "old_text": "value = 1", "new_text": "value = 2"})),
            text_response("값을 2로 고쳤고 실행 결과도 확인했습니다"),
        ],
        workspace_root=repo,
    )
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 60).as_list()
    rig.ledger.add_user_instruction("테스트 tests/test_app.py")
    rig.kernel.handle("값을 고쳐")
    text = rig.sink.responses[0].text
    assert text.startswith("검사 통과") and "값을 2로 고쳤고" in text


def test_chat_after_a_code_task_is_not_replaced_by_check_summary(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch)
    rig = make_rig(
        tmp_path,
        [
            tool_response(("files_edit", {"path": "src/app.py", "start_line": 1, "end_line": 1, "old_text": "value = 1", "new_text": "value = 2"})),
            text_response("고쳤습니다"),
            text_response("리스트는 바꿀 수 있고 튜플은 바꿀 수 없습니다."),
        ],
        workspace_root=repo,
    )
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 60).as_list()
    rig.ledger.add_user_instruction("테스트 tests/test_app.py")
    rig.kernel.handle("값을 고쳐")
    rig.kernel.handle("리스트와 튜플의 차이는?")
    assert rig.sink.responses[-1].text.strip().startswith("리스트는 바꿀 수 있고")
