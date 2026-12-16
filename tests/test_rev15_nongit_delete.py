"""Rev 1.5: 비git 폴더 삭제 허용과 강한 경고(G1), 거절과 도구 오류의 구분(G2)."""

from __future__ import annotations

import os

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.gateway.cards import ApprovalPolicy, risk_of
from ohbuba.models.fake import text_response, tool_response

WARN = "이 폴더는 git 저장소가 아니라서 삭제하면 되돌릴 수 없습니다."


def _plain(tmp_path, names):
    ws = tmp_path / "plain"
    ws.mkdir()
    for n in names:
        (ws / n).write_text("x\n", encoding="utf-8")
    return ws


def _delete(path):
    return ("files_delete", {"path": path})


def _kinds(rig, tool=None):
    return [r["kind"] for r in rig.audit.rows() if tool is None or r["tool"] == tool]


def test_1_approved_delete_in_a_plain_folder_really_deletes_with_a_warning_card(tmp_path):
    ws = _plain(tmp_path, ["old.tmp", "keep.txt"])
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(_delete("old.tmp")), text_response("지웠습니다")], workspace_root=ws,
                   approver=approver)
    rig.kernel.handle("지워")
    assert not (ws / "old.tmp").exists() and (ws / "keep.txt").exists()
    card = approver.cards[0]
    assert card.warning == WARN and card.reasons[0] == WARN and card.command_text == "파일 삭제: old.tmp"
    assert card.render().splitlines()[1].endswith(WARN)  # 카드 맨 위 줄
    assert "result" in _kinds(rig, "files_delete") and "tool_error" not in _kinds(rig)


def test_2_rejecting_keeps_the_file_and_tells_the_model_the_user_refused(tmp_path):
    ws = _plain(tmp_path, ["old.tmp"])
    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [tool_response(_delete("old.tmp")), text_response("안 지웠습니다")], workspace_root=ws,
                   approver=approver)
    rig.kernel.handle("지워")
    assert (ws / "old.tmp").exists()
    tool_msg = [m["content"] for m in rig.session.conversation if m["role"] == "tool"][0]
    assert "사용자가 이 행동을 거절했습니다" in tool_msg and "도구 오류" not in tool_msg
    kinds = _kinds(rig, "files_delete")
    assert "denial" in kinds and "tool_error" not in kinds and "result" not in kinds


def test_3_inside_git_nothing_changes(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", {"old.tmp": "x\n"})
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(_delete("old.tmp")), text_response("끝")], workspace_root=repo,
                   approver=approver)
    rig.kernel.handle("지워")
    card = approver.cards[0]
    assert card.warning is None and WARN not in card.reasons and "되돌릴 수 있습니다" in card.reversible
    assert (repo / "old.tmp").exists()  # 원본은 패치를 합칠 때만 바뀐다


def test_4_batch_card_in_a_plain_folder_has_the_warning_and_counts_once(tmp_path):
    names = [f"f{i}.tmp" for i in range(11)]
    ws = _plain(tmp_path, names)
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(*[_delete(n) for n in names]), text_response("끝")], workspace_root=ws,
                   approver=approver)
    rig.kernel.handle("지워")
    assert len(approver.cards) == 1 and approver.cards[0].warning == WARN and "묶음" in approver.cards[0].title
    assert not any((ws / n).exists() for n in names)


def test_5_a_tool_error_is_not_described_as_a_refusal(tmp_path):
    ws = _plain(tmp_path, ["a.txt"])
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(_delete("missing.tmp")), text_response("없네요")], workspace_root=ws,
                   approver=approver)
    rig.kernel.handle("지워")
    msg = [m["content"] for m in rig.session.conversation if m["role"] == "tool"][0]
    assert "도구 오류" in msg and "거절" not in msg and not approver.cards
    kinds = _kinds(rig, "files_delete")
    assert "tool_error" in kinds and "denial" not in kinds


def test_6_error_after_approval_is_reported_as_approved_but_failed(tmp_path, monkeypatch):
    ws = _plain(tmp_path, ["old.tmp"])

    def vanish(card):  # 승인한 뒤 실행 전에 파일이 사라진 경우
        os.remove(ws / "old.tmp")

    approver = ScriptedApprover(True, on_ask=vanish)
    rig = make_rig(tmp_path, [tool_response(_delete("old.tmp")), text_response("없네요")], workspace_root=ws,
                   approver=approver)
    rig.kernel.handle("지워")
    msg = [m["content"] for m in rig.session.conversation if m["role"] == "tool"][0]
    assert "승인됨, 실행 중 오류" in msg and "거절" not in msg
    rows = [r for r in rig.audit.rows() if r["kind"] == "tool_error"]
    assert rows and rows[-1]["detail"].startswith("승인됨, 실행 중 오류")


def test_7_shell_rm_card_warns_in_a_plain_folder(tmp_path):
    ws = _plain(tmp_path, ["old.tmp"])
    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": "rm old.tmp"})), text_response("안 지움")],
                   workspace_root=ws, approver=approver)
    rig.kernel.handle("지워")
    card = approver.cards[0]
    assert card.warning == WARN and card.reasons[0] == WARN and card.command_text == "rm old.tmp"
    assert (ws / "old.tmp").exists()


def test_8_the_nongit_delete_card_is_high_risk_and_not_approvable_remotely(tmp_path):
    ws = _plain(tmp_path, ["old.tmp"])
    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [tool_response(_delete("old.tmp")), text_response("x")], workspace_root=ws,
                   approver=approver)
    rig.kernel.handle("지워")
    card = approver.cards[0]
    assert card.risk == "high"
    can, _, why = ApprovalPolicy().decide(risk_of(card.risk), "low")
    assert can is False and "컴퓨터에서 확인해 주세요" in why
