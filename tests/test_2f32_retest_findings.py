"""2F-32 재시험 발견 사항: 자동 통과의 감사 기록 문구, 큰 요청의 첫 plan_set, 없는 파일의 files_edit. 임시 폴더·가짜 모델만 쓴다."""
from __future__ import annotations

import json
import os
import sys

import pytest

from fakes import make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.gateway.base import ApprovalReply
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities
from ohbuba.kernel.work_contract import MIN_SEEDED, extract_deliverables
from ohbuba.models.base import ModelResponse, ToolCall, Usage
from ohbuba.models.fake import text_response, tool_response
from ohbuba.tools.base import ToolEnv, ToolLimits, ToolRegistry
from ohbuba.tools.files_edit import FilesEdit
from ohbuba.tools.workspace import Workspace

sys.path.insert(0, os.path.dirname(__file__))
from approval_2c.common import log_rows  # noqa: E402
from test_gateway import HIGH, FakeChannel  # noqa: E402

OUTSIDE_READ = ("files_read", {"path": "/etc/hostname"})


def _hub_rig(tmp_path, monkeypatch, steps, *, mode, click=False):
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {"a.txt": "x\n"})
    gw = Gateway()
    replies = [(lambda v: ApprovalReply(v.card_id, True, "u1"))] if click else None
    ch = FakeChannel(replies=replies)
    gw.connect("web", ch, security=HIGH, capabilities=Capabilities(approval_buttons=True), remote=False)
    gw._origin = "web"
    if mode == "auto":
        assert gw.enable_auto_mode(local=True, confirmed=True) is None
    else:
        gw.set_approval_mode(mode)
    rig = make_rig(tmp_path, steps, workspace_root=ws, approver=gw)
    return rig, gw, ch


def _approvals(rig):
    return [r["detail"] for r in rig.audit.rows("approval")]


# ---------------------------------------------------------------- 4.A 감사 기록 문구
def test_user_clicked_approval_is_logged_as_user_approval(tmp_path, monkeypatch):
    rig, gw, ch = _hub_rig(tmp_path, monkeypatch, [tool_response(("shell_run", {"command": "git push origin main"})), text_response("끝")],
                          mode="medium_up", click=True)
    rig.kernel.handle("올려줘")
    assert len(ch.views) == 1 and gw.last_outcome == "approved" and gw.last_card_id  # 사용자가 카드를 보고 눌렀다
    details = _approvals(rig)
    assert len(details) == 1 and details[0].startswith("사용자가 승인함: ")
    assert [r["result"] for r in log_rows()] == ["허용"]


@pytest.mark.parametrize("mode", ["high_only"])
def test_hub_auto_pass_is_not_logged_as_user_approval(tmp_path, monkeypatch, mode):
    rig, gw, ch = _hub_rig(tmp_path, monkeypatch, [tool_response(OUTSIDE_READ), text_response("끝")], mode=mode)
    rig.kernel.handle("호스트 이름을 확인해줘")
    assert ch.views == [] and gw.last_outcome == "" and gw.last_card_id == ""  # 카드 없이 모드 규칙으로 통과
    details = _approvals(rig)
    assert len(details) == 1 and details[0].startswith("자동 통과(승인 모드 규칙): ")
    assert not any("사용자가 승인함" in d for d in details)
    rows = log_rows()
    assert [r for r in rows if r["result"] != "카드 없음"] == []  # 자동 통과를 승인·거절로 남기지 않는다
    # 카드 없이 진행한 이유 이름은 남긴다(카드 줄이기 4단계). 대상·인자·카드 번호는 적지 않는다
    assert [(r["why"], r["target"], r["card"]) for r in rows] == [("승인 모드 자동 통과", "", "")]


def test_scripted_approver_without_outcome_keeps_user_approval_wording(tmp_path, monkeypatch):
    from fakes import ScriptedApprover
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {"a.txt": "x\n"})
    rig = make_rig(tmp_path, [tool_response(OUTSIDE_READ), text_response("끝")], workspace_root=ws,
                   approver=ScriptedApprover(True))
    rig.kernel.handle("호스트 이름을 확인해줘")
    details = _approvals(rig)
    assert len(details) == 1 and details[0].startswith("사용자가 승인함: ")


# ---------------------------------------------------------------- 4.B plan_set
def _tc(i, name, **args):
    return ModelResponse(text="", tool_calls=(ToolCall(f"c{i}", name, json.dumps(args)),), usage=Usage(10, 10))


def _answer(text):
    return ModelResponse(text=text, tool_calls=(), usage=Usage(10, 10))


def _tool_texts(k):
    return [m["content"] for m in k._session.conversation if m.get("role") == "tool"]


BIG = "작은 앱을 만들어 설치 파일, 사용 설명서, 시험 보고서를 제출해줘"
PLAN = {"goal": "산출물", "steps": ["설치 파일", "설명서", "보고서"]}


def test_big_multi_deliverable_request_can_plan_on_first_call(tmp_path, monkeypatch):
    from test_2f13_work_contract_and_plan_grant import _make_kernel, _ScriptedModel
    monkeypatch.setenv("HOME", str(tmp_path))
    assert len(extract_deliverables(BIG)) >= MIN_SEEDED
    model = _ScriptedModel([_tc(1, "plan_set", **PLAN), _answer("계획을 세웠습니다."), _answer("계획을 세웠습니다.")])
    k, sink, _, _ = _make_kernel(tmp_path, model)
    k.handle(BIG)
    assert k._session.plan is not None and k._session.plan.goal == "산출물"
    assert not any("아직 다른 도구를 쓰지 않았습니다" in t for t in _tool_texts(k))


@pytest.mark.parametrize("message", ["안녕", "이 컴퓨터의 나노봇 스킬을 실행해줘", "서버 상태 알려줘"])
def test_simple_request_first_plan_set_is_still_rejected(tmp_path, monkeypatch, message):
    from test_2f13_work_contract_and_plan_grant import _make_kernel, _ScriptedModel
    monkeypatch.setenv("HOME", str(tmp_path))
    model = _ScriptedModel([_tc(1, "plan_set", **PLAN), _answer("답합니다.")])
    k, sink, _, _ = _make_kernel(tmp_path, model)
    k.handle(message)
    assert k._session.plan is None
    assert any("아직 다른 도구를 쓰지 않았습니다" in t for t in _tool_texts(k))


def test_model_listed_requirements_do_not_unlock_first_plan_on_greeting(tmp_path, monkeypatch):
    from test_2f13_work_contract_and_plan_grant import _make_kernel, _ScriptedModel
    monkeypatch.setenv("HOME", str(tmp_path))
    reqs = ["1 | 하나 | open | ", "2 | 둘 | open | ", "3 | 셋 | open | "]
    model = _ScriptedModel([_tc(1, "plan_set", **PLAN, requirements=reqs), _answer("답합니다.")])
    k, sink, _, _ = _make_kernel(tmp_path, model)
    k.handle("안녕")
    assert k._session.plan is None


# ---------------------------------------------------------------- 4.C files_edit 없는 파일
def test_files_edit_on_missing_file_fails_with_new_file_guidance(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    ws_dir = make_repo(tmp_path / "ws", {"a.txt": "x\n"})
    env = ToolEnv(Workspace([ws_dir]), ToolLimits(), session_id="s" * 32)
    registry = ToolRegistry([FilesEdit()])
    args = {"path": "new_report.md", "start_line": 1, "end_line": 3, "old_text": "a\nb\nc", "new_text": "x" * 20000}
    result = registry.execute("files_edit", json.dumps(args), env)
    assert not result.ok
    assert "파일이 없어 고칠 수 없음" in result.text
    assert "start_line=1, end_line=0" in result.text and 'old_text=""' in result.text
    assert not (ws_dir / "new_report.md").exists()
    created = registry.execute("files_edit", json.dumps(
        {"path": "new_report.md", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "새 내용\n"}), env)
    assert created.ok and "new_report.md" in created.text  # 안내한 새 파일 형식으로는 만들어진다(작업 복사본에)
