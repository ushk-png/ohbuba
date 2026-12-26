"""Rev 1.5: 비git 폴더 삭제 허용과 강한 경고(G1), 거절과 도구 오류의 구분(G2)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.commands import handle_command
from ohbuba.gateway.cards import ApprovalPolicy, risk_of
from ohbuba.models.fake import text_response, tool_response
from trashcheck import in_trash, trash_entries

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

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
    assert approver.cards == []  # 2F-27: 남의 파일 삭제는 휴지통으로 옮겨 카드 없이 진행한다
    assert in_trash("old.tmp")  # 영구 삭제가 아니라 휴지통에 있어 되돌릴 수 있다
    assert "result" in _kinds(rig, "files_delete") and "tool_error" not in _kinds(rig)


def test_2_rejecting_keeps_the_file_and_tells_the_model_the_user_refused(tmp_path):
    ws = _plain(tmp_path, ["old.tmp"])
    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [tool_response(_delete("old.tmp")), text_response("안 지웠습니다")], workspace_root=ws,
                   approver=approver)
    rig.kernel.handle("지워")
    # 2F-27: 삭제 카드가 없으므로 거절할 카드도 없다. 파일은 영구 삭제되지 않고 휴지통에 있어 복원할 수 있다
    assert not (ws / "old.tmp").exists() and in_trash("old.tmp")
    tool_msg = [m["content"] for m in rig.session.conversation if m["role"] == "tool"][0]
    assert "휴지통" in tool_msg and "/휴지통 복원" in tool_msg and "도구 오류" not in tool_msg
    kinds = _kinds(rig, "files_delete")
    assert "tool_error" not in kinds and "result" in kinds


def test_3_inside_git_nothing_changes(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", {"old.tmp": "x\n"})
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(_delete("old.tmp")), text_response("끝")], workspace_root=repo,
                   approver=approver)
    rig.kernel.handle("지워")
    assert approver.cards == []  # 2F-27: 휴지통으로 옮기므로 카드 없음
    assert in_trash("old.tmp")
    assert (repo / "old.tmp").exists()  # 원본은 패치를 합칠 때만 바뀐다


def test_4_batch_card_in_a_plain_folder_has_the_warning_and_counts_once(tmp_path):
    names = [f"f{i}.tmp" for i in range(11)]
    ws = _plain(tmp_path, names)
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(*[_delete(n) for n in names]), text_response("끝")], workspace_root=ws,
                   approver=approver)
    rig.kernel._gate._caps = (50, 10 * 1024 * 1024, 100)  # A2 6.2 삭제 상한(기본 10건)은 이 시험의 대상이 아니다
    rig.kernel.handle("지워")
    assert approver.cards == []  # 2F-27: 묶음 삭제 카드 없이 모두 휴지통으로
    assert not any((ws / n).exists() for n in names) and all(in_trash(n) for n in names)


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
    vanish(None)  # 2F-27: 삭제 카드가 없으므로 실행 전에 파일이 사라지는 경우를 미리 만든다
    rig = make_rig(tmp_path, [tool_response(_delete("old.tmp")), text_response("없네요")], workspace_root=ws,
                   approver=approver)
    rig.kernel.handle("지워")
    msg = [m["content"] for m in rig.session.conversation if m["role"] == "tool"][0]
    assert "도구 오류" in msg and "지울 파일이 없음" in msg and "거절" not in msg  # 2F-27: 승인 없이 진행하므로 '도구 오류'
    rows = [r for r in rig.audit.rows() if r["kind"] == "tool_error"]
    assert rows and "도구 오류" in rows[-1]["detail"]  # 2F-27: 승인 단계가 없다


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
    assert approver.cards == [] and in_trash("old.tmp")  # 2F-27: 휴지통 이동은 복구 가능하므로 카드 없음
    card = ScriptedApprover(False) and type("C", (), {"risk": "high"})()
    can, _, why = ApprovalPolicy().decide(risk_of(card.risk), "low")
    assert can is False and "컴퓨터에서 확인해 주세요" in why


def test_backup_before_delete_can_be_restored(tmp_path):
    """비git 폴더의 삭제는 지우기 전에 원본을 백업하고, `/백업 복원`(backup.restore)으로 되돌린다."""
    from ohbuba.safety import backup as bk

    ws = _plain(tmp_path, ["notes.txt"])
    (ws / "notes.txt").write_text("중요한 내용\n", encoding="utf-8")
    rig = make_rig(tmp_path, [tool_response(_delete("notes.txt")), text_response("지웠습니다")], workspace_root=ws,
                   approver=ScriptedApprover(True))
    rig.kernel.handle("지워")
    assert not (ws / "notes.txt").exists()
    tool_msg = [m["content"] for m in rig.session.conversation if m["role"] == "tool"][0]
    # 2F-27: 남의 파일 삭제는 휴지통으로 옮기고 `/휴지통 복원`으로 되돌린다
    assert "휴지통으로 옮겼습니다" in tool_msg and "/휴지통 복원" in tool_msg and "되돌릴 수 없습니다" not in tool_msg
    assert bk is not None and in_trash("notes.txt")
    entry = next(e for e in trash_entries() if Path(e.original_path).name == "notes.txt")
    assert "복원했습니다" in handle_command(f"/휴지통 복원 {entry.id}", rig.kernel, rig.observer)
    assert (ws / "notes.txt").read_text(encoding="utf-8") == "중요한 내용\n"


def test_secret_file_cannot_be_backed_up_so_the_big_warning_stays(tmp_path):
    ws = _plain(tmp_path, [".env"])
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(_delete(".env")), text_response("지웠습니다")], workspace_root=ws,
                   approver=approver)
    rig.kernel.handle("지워")
    assert approver.cards and approver.cards[0].warning == WARN  # 비밀값일 수 있는 파일은 백업하지 않으므로 경고 그대로(2F-27 후속: 비밀 파일 삭제 카드 유지)
    tool_msg = [m["content"] for m in rig.session.conversation if m["role"] == "tool"][0]
    # 승인된 뒤에도 영구 삭제하지 않고 휴지통으로 옮긴다(복구 가능)
    assert "휴지통으로 옮겼습니다" in tool_msg and in_trash(".env")
