"""4단계 직접 시험에서 나온 네 가지: 시험 금지, 시험 없는 새 함수, 실행 없는 '모델 검사', import 줄 헛보류."""

from __future__ import annotations

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.checks.constraints import tests_forbidden as forbidden
from ohbuba.checks.runtime import BoundChecks, NamedCheck
from ohbuba.config import Config
from ohbuba.kernel.verify_status import (
    UNVERIFIED,
    VERIFIED,
    TestDiffReport,
    VerifyInput,
    classify_test_diff,
    judge_verification,
)
from ohbuba.models.fake import text_response, tool_response

ADD = "def add(a, b):\n    return a + b"


@pytest.mark.parametrize("text", [
    "제곱 함수를 추가해 줘. 시험은 돌리지 마", "테스트 돌리지 말고 고쳐", "테스트하지 마", "pytest는 실행하지 않아도 돼",
    "시험을 돌릴 필요 없어", "don't run the tests", "fix it without running tests",
])
def test_no_tests_phrases(text):
    assert forbidden([text])


@pytest.mark.parametrize("text", [
    "시험을 돌려 줘", "테스트 파일은 고치지 마", "시험이 안 돌아가", "run the tests", "keep.txt는 건드리지 마",
])
def test_other_phrases_do_not_forbid_tests(text):
    assert not forbidden([text])


def _run(tmp_path, monkeypatch, request, new_code, test_file):
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "h"))
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {"calc.py": ADD + "\n", "test_calc.py": test_file})
    cfg = Config()
    cfg.raw["intent"] = {"enabled": False}
    steps = [tool_response(("files_edit", {"path": "calc.py", "start_line": 1, "end_line": 2,
                                           "old_text": ADD, "new_text": new_code})),
             text_response("했습니다")]
    rig = make_rig(tmp_path, steps, config=cfg, workspace_root=ws, approver=ScriptedApprover(True))
    rig.session.profile = "coder"
    checks = BoundChecks(rig.ledger, 30, approver=ScriptedApprover(True))
    rig.kernel.completion_checks = [NamedCheck("tests", checks.tests)]
    rig.kernel.handle(request)
    response = rig.sink.responses[-1]
    return response.text, response.footer["items"][0]


ADD_TEST = "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"


def test_user_says_no_tests_so_completion_check_runs_none(tmp_path, monkeypatch):
    text, item = _run(tmp_path, monkeypatch, "주석을 달아 줘. 시험은 돌리지 마", ADD + "  # 합", ADD_TEST)
    assert "실행해 확인함" not in text
    assert item["status"] == UNVERIFIED
    assert "돌리지 말라고" in item["reason"]


def test_completion_check_still_runs_tests_without_the_instruction(tmp_path, monkeypatch):
    text, item = _run(tmp_path, monkeypatch, "주석을 달아 줘", ADD + "  # 합", ADD_TEST)
    assert "실행해 확인함" in text
    assert item["status"] == VERIFIED


def test_new_function_no_test_calls_is_unverified(tmp_path, monkeypatch):
    new = ADD + "\n\ndef square(a):\n    return a * a"
    _text, item = _run(tmp_path, monkeypatch, "제곱 함수를 추가해 줘", new, ADD_TEST)
    assert item["status"] == UNVERIFIED
    assert "square" in item["reason"]


def test_new_function_called_by_a_test_is_verified(tmp_path, monkeypatch):
    new = ADD + "\n\ndef square(a):\n    return a * a"
    test = ADD_TEST + "\n\ndef test_square():\n    from calc import square\n    assert square(3) == 9\n"
    _text, item = _run(tmp_path, monkeypatch, "제곱 함수를 추가해 줘", new, test)
    assert item["status"] == VERIFIED


def test_edit_without_any_run_is_not_model_checked():
    result = judge_verification(VerifyInput(done_source="모델", tools_used=True, checks_cleared=True, last_edit_seq=1))
    assert result.status == UNVERIFIED


def _diff(removed: str, added: str) -> str:
    return ("diff --git a/test_calc.py b/test_calc.py\n--- a/test_calc.py\n+++ b/test_calc.py\n"
            f"@@ -1 +1 @@\n-{removed}\n+{added}\n")


@pytest.mark.parametrize("removed,added,modified", [
    ("from calc import add", "from calc import add, multiply", False),
    ("from calc import add, sub", "from calc import add", True),
    ("from calc import add", "from other import add, multiply", True),
    ("from calc import add", "from calc import add, fake as add", True),
    ("    assert add(1, 2) == 3", "    assert add(1, 2) > 0", True),
])
def test_import_line_growth_is_not_a_test_change(removed, added, modified):
    report = classify_test_diff(_diff(removed, added), ("test_calc.py",))
    assert report.existing_test_modified is modified
    assert isinstance(report, TestDiffReport)


def test_later_run_does_not_blame_a_function_added_earlier(tmp_path, monkeypatch):
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "h"))
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {"calc.py": ADD + "\n", "test_calc.py": ADD_TEST})
    cfg = Config()
    cfg.raw["intent"] = {"enabled": False}
    with_square = ADD + "\n\ndef square(a):\n    return a * a"
    steps = [tool_response(("files_edit", {"path": "calc.py", "start_line": 1, "end_line": 2,
                                           "old_text": ADD, "new_text": with_square})),
             text_response("했습니다"),
             tool_response(("files_edit", {"path": "calc.py", "start_line": 1, "end_line": 1,
                                           "old_text": "def add(a, b):", "new_text": "def add(a, b):  # 합"})),
             text_response("했습니다")]
    rig = make_rig(tmp_path, steps, config=cfg, workspace_root=ws, approver=ScriptedApprover(True))
    rig.session.profile = "coder"
    checks = BoundChecks(rig.ledger, 30, approver=ScriptedApprover(True))
    rig.kernel.completion_checks = [NamedCheck("tests", checks.tests)]
    rig.kernel.handle("제곱 함수를 추가해 줘. 시험은 돌리지 마")
    assert "- 시험은 돌리지 않음" in rig.sink.responses[-1].text
    assert "tests: 통과" not in rig.sink.responses[-1].text
    rig.kernel.handle("주석을 달아 줘")
    item = rig.sink.responses[-1].footer["items"][0]
    assert item["status"] == VERIFIED, item
