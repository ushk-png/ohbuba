"""Rev 1.4 F1: 테스트 명령 자동 감지, 확인 카드 한 번, 미지정은 실패가 아니다."""

from __future__ import annotations

import json
import sys

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.checks.runtime import BoundChecks
from ohbuba.checks.testdetect import detect_test_command
from ohbuba.models.fake import text_response, tool_response

EDIT = ("files_edit", {"path": "app.py", "start_line": 1, "end_line": 1, "old_text": "value = 1", "new_text": "value = 2"})
PASS_TEST = "def test_ok():\n    assert True\n"
FAIL_TEST = "def test_bad():\n    assert False\n"


def test_detection_order(tmp_path):
    py = tmp_path / "py"
    (py / "tests").mkdir(parents=True)
    assert detect_test_command(py).argv[:3] == (sys.executable, "-m", "pytest")
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "pyproject.toml").write_text("[tool.pytest.ini_options]\nq=1\n", encoding="utf-8")
    assert detect_test_command(cfg).label == "python -m pytest"
    node = tmp_path / "node"
    node.mkdir()
    (node / "package.json").write_text(json.dumps({"scripts": {"test": "jest"}}), encoding="utf-8")
    assert detect_test_command(node).label == "npm test"
    (node / "package.json").write_text(json.dumps({"scripts": {"build": "x"}}), encoding="utf-8")
    assert detect_test_command(node) is None
    rust = tmp_path / "rust"
    rust.mkdir()
    (rust / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
    assert detect_test_command(rust).label == "cargo test"
    go = tmp_path / "go"
    go.mkdir()
    (go / "go.mod").write_text("module x\n", encoding="utf-8")
    assert detect_test_command(go).label == "go test ./..."
    empty = tmp_path / "empty"
    empty.mkdir()
    assert detect_test_command(empty) is None


def _rig(tmp_path, monkeypatch, steps, files, approver, profile="coder"):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", files)
    rig = make_rig(tmp_path, steps, workspace_root=repo, approver=approver)
    rig.session.profile = profile
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 60, approver).as_list()
    return rig


def test_card_once_then_tests_run_and_pass(tmp_path, monkeypatch):
    approver = ScriptedApprover(True)
    rig = _rig(tmp_path, monkeypatch, [tool_response(EDIT), text_response("고쳤습니다"),
                                       tool_response(("files_edit", {
                                           "path": "app.py", "start_line": 1, "end_line": 1,
                                           "old_text": "value = 2", "new_text": "value = 3"})),
                                       text_response("또 고쳤습니다")],
               {"app.py": "value = 1\n", "tests/test_a.py": PASS_TEST}, approver)
    rig.kernel.handle("고쳐")
    rig.kernel.handle("또 고쳐")
    cards = [c for c in approver.cards if c.tool == "completion_check"]
    assert len(cards) == 1 and "pytest" in cards[0].command_text  # 세션에서 한 번만
    assert all(r.outcome == "answer" for r in rig.sink.responses)
    assert "- 코드를 실행해 확인함(테스트 1개 통과)" in rig.sink.responses[0].text  # 묶음 A4: 테스트 줄은 실제 실행 확인 한 줄
    assert "python -m pytest" in rig.kernel.status_info().test_command


def test_failing_detected_tests_fail_the_check(tmp_path, monkeypatch):
    approver = ScriptedApprover(True)
    rig = _rig(tmp_path, monkeypatch, [tool_response(EDIT), text_response("고쳤습니다"), text_response("다시 고쳤습니다")],
               {"app.py": "value = 1\n", "tests/test_a.py": FAIL_TEST}, approver)
    rig.kernel.handle("고쳐")
    assert rig.sink.responses[0].outcome == "error" and "검사 실패" in rig.sink.responses[0].text


def test_decline_is_not_a_failure_and_never_asks_again(tmp_path, monkeypatch):
    approver = ScriptedApprover(False)
    rig = _rig(tmp_path, monkeypatch, [tool_response(EDIT), text_response("고쳤습니다"),
                                       tool_response(("files_edit", {
                                           "path": "app.py", "start_line": 1, "end_line": 1,
                                           "old_text": "value = 2", "new_text": "value = 3"})),
                                       text_response("또")],
               {"app.py": "value = 1\n", "tests/test_a.py": FAIL_TEST}, approver)
    rig.kernel.handle("고쳐")
    rig.kernel.handle("또 고쳐")
    assert len([c for c in approver.cards if c.tool == "completion_check"]) == 1
    for response in rig.sink.responses:
        assert response.outcome == "answer"
        assert response.text.count("실행해 확인하지 않음") == 1  # 묶음 A4: 문구만 바뀜


def test_no_tests_found_adds_the_note_once_without_failing(tmp_path, monkeypatch):
    approver = ScriptedApprover(True)
    rig = _rig(tmp_path, monkeypatch, [tool_response(EDIT), text_response("고쳤습니다")],
               {"app.py": "value = 1\n"}, approver)
    rig.kernel.handle("고쳐")
    reply = rig.sink.responses[0]
    assert reply.outcome == "answer" and reply.text.count("실행해 확인하지 않음") == 1  # 묶음 A4: 문구만 바뀜
    assert not [c for c in approver.cards if c.tool == "completion_check"]  # 감지 실패면 물을 것도 없다


def test_user_specified_tests_win_and_skip_the_card(tmp_path, monkeypatch):
    approver = ScriptedApprover(True)
    rig = _rig(tmp_path, monkeypatch, [tool_response(EDIT), text_response("고쳤습니다")],
               {"app.py": "value = 1\n", "tests/test_a.py": PASS_TEST}, approver)
    rig.ledger.add_user_instruction("테스트 tests/test_a.py")
    rig.kernel.handle("고쳐")
    assert not [c for c in approver.cards if c.tool == "completion_check"]
    assert rig.sink.responses[0].outcome == "answer"


def test_general_profile_is_untouched(tmp_path, monkeypatch):
    approver = ScriptedApprover(True)
    rig = _rig(tmp_path, monkeypatch, [text_response("문서 요약입니다")],
               {"README.md": "x\n", "tests/test_a.py": FAIL_TEST}, approver, profile="general")
    rig.kernel.handle("요약해")
    assert not [c for c in approver.cards if c.tool == "completion_check"]
    assert "테스트 미지정" not in rig.sink.responses[0].text


def test_time_limit_applies_to_detected_command(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    approver = ScriptedApprover(True)
    slow = "import time\n\ndef test_slow():\n    time.sleep(30)\n"
    repo = make_repo(tmp_path / "repo", {"app.py": "value = 1\n", "tests/test_a.py": slow})
    rig = make_rig(tmp_path, [tool_response(EDIT), text_response("고쳤습니다"), text_response("다시")],
                   workspace_root=repo, approver=approver)
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 1, approver).as_list()
    rig.kernel.handle("고쳐")
    reply = rig.sink.responses[0]
    assert reply.outcome == "error" and "1초 안에 끝나지 않았습니다" in reply.text
