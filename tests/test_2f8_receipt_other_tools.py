"""2F-8 R1: 영수증의 "그 밖의 도구" 칸과 "파일 변경 없음" 조건.

"파일 변경 없음"은 실행된 도구가 모두 읽기 도구(action_class READ, 공급자 서버 검색)나 내부 도구(skill_load,
skill_find, plan_set, ledger_record)일 때만 붙는다. 쓰기·명령이 아닌 나머지(기억, 예약, 말 명령, 초안, 밖으로 나가는
도구, 사용자 도구, 목록에 없는 새 도구)는 모두 "그 밖의 도구"로 센다.
가짜 모델과 임시 OHBUBA_HOME(conftest)만 쓴다.
"""

from __future__ import annotations

from typing import Any

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import git, make_repo, use_fixture_identity
from ohbuba.kernel.exit import Receipt, format_receipt
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.actions import ActionClass
from ohbuba.tools.base import ToolResult
from ohbuba.tools.registry import default_registry

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

RECEIPT = "이번 작업에서 실제로 한 일:"
NO_CHANGE = "파일 변경 없음"
EDIT = ("files_edit", {"path": "a.py", "start_line": 1, "end_line": 1, "old_text": "x = 1", "new_text": "x = 2"})
PUSH = ("git_push", {"remote": "origin", "branch": "ohbuba-test"})
SAVE = ("memory_save", {"text": "사용자는 존댓말 답변을 선호한다", "scope": "user", "evidence": "존댓말 답변을 선호해"})


def _receipt_lines(rig) -> list[str]:
    return [line for r in rig.sink.responses for line in r.text.splitlines() if line.startswith(RECEIPT)]


class NewWriteTool:
    """목록에 없는 새 쓰기 쪽 도구. 영수증이 모르는 도구는 "그 밖의 도구"로 세야 한다(안전한 쪽)."""

    name = "brand_new_tool"
    action_class = ActionClass.WORKSPACE_WRITE
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    def description(self) -> str:
        return "시험용 새 도구"

    def run(self, args: dict[str, Any], env: Any) -> ToolResult:
        return ToolResult(True, "실행됨")


def test_r1_memory_save_only_counts_as_other_tool_not_no_change(tmp_path):
    rig = make_rig(tmp_path, [tool_response(SAVE), text_response("알겠습니다.")])
    rig.kernel.handle("나는 항상 존댓말 답변을 선호해")
    assert _receipt_lines(rig) == [f"{RECEIPT} 그 밖의 도구 1회(성공 1, 실패 0)"]


def test_r1_schedule_create_counts_as_other_tool(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("schedule_create", {"name": "아침", "schedule": "매일 09:00",
                                                                  "prompt": "할 일 정리"})),
                              text_response("예약했습니다.")], approver=ScriptedApprover(True))
    rig.kernel.handle("매일 아침 9시에 할 일 정리 예약해 줘")
    (line,) = _receipt_lines(rig)
    assert "그 밖의 도구 1회" in line and NO_CHANGE not in line


def _repo_with_remote(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)  # 시험 저장소의 자동 커밋용 신원(tests/gitrepo.py)
    repo = make_repo(tmp_path / "ws", {"a.py": "x = 1\n"})
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    return repo


def test_r1_git_push_counts_as_other_tool(tmp_path, monkeypatch):
    repo = _repo_with_remote(tmp_path, monkeypatch)
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(EDIT), tool_response(PUSH), text_response("올렸습니다.")],
                   workspace_root=repo, approver=approver)
    rig.kernel.handle("a.py 고치고 ohbuba-test 브랜치에 푸시해 줘")
    assert approver.cards  # 승인을 받고 실제로 실행됐다
    assert _receipt_lines(rig) == [f"{RECEIPT} 파일 변경 1회(성공 1, 실패 0), 그 밖의 도구 1회(성공 1, 실패 0)"]


def test_r1_denied_git_push_is_not_counted(tmp_path, monkeypatch):
    repo = _repo_with_remote(tmp_path, monkeypatch)
    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [tool_response(EDIT), tool_response(PUSH), text_response("올리지 않았습니다.")],
                   workspace_root=repo, approver=approver)
    rig.kernel.handle("a.py 고치고 ohbuba-test 브랜치에 푸시해 줘")
    assert [c.tool for c in approver.cards] == ["git_push"]  # 푸시 카드를 사용자가 거절했다
    assert _receipt_lines(rig) == [f"{RECEIPT} 파일 변경 1회(성공 1, 실패 0)"]  # 게이트가 막은 호출은 세지 않는다(기존 규칙)


def test_r1_read_only_request_has_no_receipt_tail(tmp_path):  # 사용자 결정: 읽기 도구(공급자 검색 포함)만 쓴 깨끗한 턴은 꼬리표 없음
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "a.txt"}), ("files_search", {"pattern": "x"})),
                              tool_response(("memory_search", {"query": "존댓말"})),
                              text_response("내용은 x입니다.")], approver=ScriptedApprover(True))
    (rig.session.workspace.primary / "a.txt").write_text("x\n", encoding="utf-8")
    rig.kernel.handle("a.txt 읽어줘")
    assert _receipt_lines(rig) == []


def test_r1_internal_tools_only_still_say_no_file_change(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("plan_set", {"goal": "정리", "steps": ["읽기"]})),
                              tool_response(("skill_find", {"query": "정리"})),
                              tool_response(("files_read", {"path": "a.txt"})),
                              text_response("x입니다.")], approver=ScriptedApprover(True))
    (rig.session.workspace.primary / "a.txt").write_text("x\n", encoding="utf-8")
    rig.kernel.handle("a.txt 읽어줘")
    assert _receipt_lines(rig) == [f"{RECEIPT} {NO_CHANGE}"]


def test_r1_write_plus_other_tool_shows_both_in_order(tmp_path):
    new_file = ("files_edit", {"path": "a.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "x"})
    rig = make_rig(tmp_path, [tool_response(new_file), tool_response(SAVE), text_response("끝")],
                   approver=ScriptedApprover(True))
    rig.kernel.handle("a.txt 만들고, 나는 존댓말 답변을 선호해")
    assert _receipt_lines(rig) == [f"{RECEIPT} 파일 변경 1회(성공 1, 실패 0), 그 밖의 도구 1회(성공 1, 실패 0)"]


def test_r1_unknown_new_write_tool_counts_as_other_tool(tmp_path):
    tools = default_registry().with_extra([NewWriteTool()])
    rig = make_rig(tmp_path, [tool_response(("brand_new_tool", {})), text_response("끝")],
                   approver=ScriptedApprover(True), tools=tools)
    rig.kernel.handle("새 도구 써 줘")
    (line,) = _receipt_lines(rig)
    assert "그 밖의 도구 1회(성공 1, 실패 0)" in line and NO_CHANGE not in line
    assert "brand_new_tool" not in line  # 도구 이름은 넣지 않는다


def test_r1_wording_order_is_write_command_other_then_timeout():
    line = format_receipt(Receipt(writes_ok=1, commands_ok=1, commands_failed=1, commands_timed_out=1,
                                  others_ok=2, others_failed=1))
    assert line == (f"{RECEIPT} 파일 변경 1회(성공 1, 실패 0), 명령 2회(성공 1, 실패 1), "
                    "그 밖의 도구 3회(성공 2, 실패 1), 시간 초과 1회(실제 변경 여부는 알 수 없음)")
    assert format_receipt(Receipt(others_ok=2)) == f"{RECEIPT} 그 밖의 도구 2회(성공 2, 실패 0)"
    assert format_receipt(Receipt()) == f"{RECEIPT} {NO_CHANGE}"

