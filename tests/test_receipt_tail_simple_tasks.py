"""영수증 꼬리표("이번 작업에서 실제로 한 일", "검사 통과…")는 파일을 바꿨거나 명령을 실행한 턴에만 붙는다.
읽기만 한 깨끗한 턴에는 없고, 실패한 호출·거절된 카드·멈춘 턴·약속만 한 턴에는 유지한다. 가짜 모델·임시 HOME만 쓴다."""

from __future__ import annotations

import os
import sys

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo
from ohbuba.kernel.exit import Receipt, receipt_line
from ohbuba.kernel.loop import _RunState
from ohbuba.models.fake import text_response, tool_response

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

RECEIPT = "이번 작업에서 실제로 한 일:"
PY = f'"{sys.executable}"' if os.name != "nt" else f"& '{sys.executable}'"


def _lines(rig):
    return [line for r in rig.sink.responses for line in r.text.splitlines() if line.startswith(RECEIPT)]


def _texts(rig):
    return "\n".join(r.text for r in rig.sink.responses)


# ------------------------------------------------------------ 규칙 함수
def test_nothing_counted_and_clean_has_no_tail():
    assert receipt_line(Receipt()) is None


@pytest.mark.parametrize("receipt", [
    Receipt(writes_ok=1), Receipt(writes_failed=1), Receipt(commands_ok=1), Receipt(commands_failed=1, commands_timed_out=1),
    Receipt(others_ok=1), Receipt(others_failed=1),
    Receipt(failed_calls=1),                  # 읽기만 했어도 실패·거절이 있었다
    Receipt(promised_only=True),
])
def test_these_keep_the_tail(receipt):
    line = receipt_line(receipt)
    assert line is not None and line.startswith(RECEIPT)


def test_a_stopped_turn_keeps_the_tail_even_when_only_reads_ran():
    assert receipt_line(Receipt(), stopped=True) == RECEIPT + " 파일 변경 없음"


# ------------------------------------------------------------ 끝에서 끝까지(가짜 모델)
def test_read_only_turn_has_no_tail(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "a.txt"}), ("files_search", {"pattern": "x"})),
                              text_response("내용은 x입니다.")], approver=ScriptedApprover(True))
    (rig.session.workspace.primary / "a.txt").write_text("x\n", encoding="utf-8")
    rig.kernel.handle("a.txt 읽어줘")
    assert _lines(rig) == [] and "검사 통과" not in _texts(rig) and rig.sink.responses[-1].text == "내용은 x입니다."


def test_turn_that_changed_a_file_has_the_tail(tmp_path):
    new = ("files_edit", {"path": "a.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "x"})
    rig = make_rig(tmp_path, [tool_response(new), text_response("만들었습니다.")], approver=ScriptedApprover(True))
    rig.kernel.handle("a.txt 만들어")
    assert _lines(rig) == [f"{RECEIPT} 파일 변경 1회(성공 1, 실패 0)"]


def test_turn_that_ran_a_command_has_the_tail(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": "pwd"})), text_response("확인했습니다.")],
                   approver=ScriptedApprover(True))
    rig.kernel.handle("어디야")
    assert _lines(rig) == [f"{RECEIPT} 명령 1회(성공 1, 실패 0)"]


def test_a_failed_read_keeps_the_tail(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "없는파일.txt"})), text_response("파일이 없습니다.")],
                   approver=ScriptedApprover(True))
    rig.kernel.handle("읽어줘")
    assert _lines(rig) == [f"{RECEIPT} 파일 변경 없음"]


def test_a_card_the_user_refused_keeps_the_tail(tmp_path):
    outside = tmp_path / "outside_target.txt"
    repo = make_repo(tmp_path / "ws", {"a.txt": "x\n"})
    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": f'{PY} -c "print(1)" > "{outside}"'})),
                              text_response("저장하지 못했습니다.")], approver=approver, workspace_root=repo)
    rig.kernel.handle("밖에 저장해줘")
    assert approver.cards and not outside.exists()
    assert _lines(rig) == [f"{RECEIPT} 파일 변경 없음"]


def test_a_turn_without_tools_has_no_tail(tmp_path):
    rig = make_rig(tmp_path, [text_response("안녕하세요.")], approver=ScriptedApprover(True))
    rig.kernel.handle("안녕")
    assert _lines(rig) == []


def test_the_kernel_keeps_the_tail_for_a_stopped_turn(tmp_path):
    rig = make_rig(tmp_path, [text_response("x")], approver=ScriptedApprover(True))
    run = _RunState(run_id=1, started=0.0)
    run.tools_used = True
    assert rig.kernel._receipt_line(run) is None
    assert rig.kernel._receipt_line(run, stopped=True) == RECEIPT + " 파일 변경 없음"
