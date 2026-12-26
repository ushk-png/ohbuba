"""Rev 1.6: 비git 폴더 편집 안전망(H1 경고 카드·백업·복원, H2 git_push 안내, H3 mv/cp 덮어쓰기 카드)."""

from __future__ import annotations

import json

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import backup

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)


def _plain(tmp_path, files):
    ws = tmp_path / "plain"
    ws.mkdir()
    for n, body in files.items():
        (ws / n).write_text(body, encoding="utf-8")
    return ws


def _edit(path, old, new, line=1):
    return ("files_edit", {"path": path, "start_line": line, "end_line": line, "old_text": old, "new_text": new})


def _create(path, body="n\n"):
    return ("files_edit", {"path": path, "start_line": 1, "end_line": 0, "old_text": "", "new_text": body})


def _manifest(rig):
    return json.loads((ohbuba_home() / "backups" / rig.session.session_id / "manifest.json").read_text("utf-8"))


def _tool_msgs(rig):
    return [m["content"] for m in rig.session.conversation if m["role"] == "tool"]


def test_t1_first_edit_shows_a_warning_card_and_the_second_edit_does_not(tmp_path):
    ws = _plain(tmp_path, {"a.txt": "alpha\nbeta\n"})
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(_edit("a.txt", "alpha", "ALPHA")),
                              tool_response(_edit("a.txt", "beta", "BETA", 2)), text_response("끝")],
                   workspace_root=ws, approver=approver)
    rig.kernel.handle("고쳐")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "ALPHA\nBETA\n"
    assert len(approver.cards) == 1
    card = approver.cards[0]
    assert card.warning and "자동 되돌리기가 없습니다" in card.warning and card.reasons[0] == card.warning
    assert "백업" in card.warning and "~/.ohbuba/" in card.warning


def test_t2_refusal_leaves_the_file_and_is_reported_as_a_user_refusal(tmp_path):
    ws = _plain(tmp_path, {"a.txt": "alpha\n"})
    rig = make_rig(tmp_path, [tool_response(_edit("a.txt", "alpha", "X")), text_response("안 고침")],
                   workspace_root=ws, approver=ScriptedApprover(False))
    rig.kernel.handle("고쳐")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "alpha\n"
    assert "사용자가 이 행동을 거절했습니다" in _tool_msgs(rig)[0] and "도구 오류" not in _tool_msgs(rig)[0]
    kinds = [r["kind"] for r in rig.audit.rows() if r["tool"] == "files_edit"]
    assert "denial" in kinds and "tool_error" not in kinds


def test_t3_original_is_backed_up_once_and_not_overwritten_by_later_edits(tmp_path):
    ws = _plain(tmp_path, {"a.txt": "alpha\nbeta\n"})
    rig = make_rig(tmp_path, [tool_response(_edit("a.txt", "alpha", "ONE")),
                              tool_response(_edit("a.txt", "beta", "TWO", 2)), text_response("끝")],
                   workspace_root=ws, approver=ScriptedApprover(True))
    rig.kernel.handle("고쳐")
    copies = list((ohbuba_home() / "backups" / rig.session.session_id).glob("*/a.txt"))
    assert len(copies) == 1 and copies[0].read_text(encoding="utf-8") == "alpha\nbeta\n"
    assert [e["path"] for e in _manifest(rig)["backed_up"]] == ["a.txt"]


def test_t4_new_files_have_no_backup_and_are_listed_as_created(tmp_path):
    ws = _plain(tmp_path, {})
    rig = make_rig(tmp_path, [tool_response(_create("new.txt")), text_response("끝")], workspace_root=ws,
                   approver=ScriptedApprover(True))
    rig.kernel.handle("만들어")
    assert (ws / "new.txt").read_text(encoding="utf-8") == "n\n"
    mf = _manifest(rig)
    assert [e["path"] for e in mf["created"]] == ["new.txt"] and mf["backed_up"] == []
    assert not list((ohbuba_home() / "backups" / rig.session.session_id).glob("*/new.txt"))


def test_t5_big_and_secret_files_skip_backup_and_say_so_on_the_card(tmp_path):
    ws = _plain(tmp_path, {".env": "KEY=fake\n"})
    (ws / "big.txt").write_bytes(b"x\n" * (6 * 1024 * 1024))  # 12MB
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(_edit(".env", "KEY=fake", "KEY=other")),
                              tool_response(_edit("big.txt", "x", "y")), text_response("끝")],
                   workspace_root=ws, approver=approver)
    rig.kernel.handle("고쳐")
    assert len(approver.cards) == 2  # 첫 경고 카드 + 큰 파일 카드(경고는 이미 허용했지만 백업을 못 하므로 다시 묻는다)
    assert any("비밀값" in r for r in approver.cards[0].reasons)
    assert any("너무 커서 백업하지 못했습니다" in r for r in approver.cards[1].reasons)
    mf = _manifest(rig)
    assert mf["backed_up"] == [] and {e["path"] for e in mf["skipped"]} == {".env", "big.txt"}


def test_t5b_big_file_refused_stays_untouched(tmp_path):
    ws = _plain(tmp_path, {})
    (ws / "big.txt").write_bytes(b"x\n" * (6 * 1024 * 1024))
    rig = make_rig(tmp_path, [tool_response(_edit("big.txt", "x", "y")), text_response("끝")], workspace_root=ws,
                   approver=ScriptedApprover(False))
    rig.kernel.handle("고쳐")
    assert (ws / "big.txt").read_bytes().startswith(b"x\n")


def test_t6_restore_returns_the_original_and_only_lists_created_files(tmp_path):
    ws = _plain(tmp_path, {"a.txt": "alpha\n"})
    rig = make_rig(tmp_path, [tool_response(_edit("a.txt", "alpha", "CHANGED")), tool_response(_create("n.txt")),
                              text_response("끝")], workspace_root=ws, approver=ScriptedApprover(True))
    rig.kernel.handle("고쳐")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "CHANGED\n"
    out = backup.restore(ohbuba_home(), rig.session.session_id)
    assert (ws / "a.txt").read_text(encoding="utf-8") == "alpha\n"
    assert "a.txt" in out and "n.txt" in out and (ws / "n.txt").exists()  # 새 파일은 지우지 않는다
    assert backup.list_sessions(ohbuba_home())[0]["session"] == rig.session.session_id


def test_t7_git_push_in_a_plain_folder_is_a_clear_tool_error(tmp_path):
    ws = _plain(tmp_path, {"a.txt": "x\n"})
    rig = make_rig(tmp_path, [tool_response(("git_push", {"remote": "origin", "branch": "ohbuba/x"})),
                              text_response("안 됨")], workspace_root=ws, approver=ScriptedApprover(True))
    rig.kernel.handle("올려")
    msg = _tool_msgs(rig)[0]
    assert "git 저장소가 아니라 push할 수 없음" in msg and "no changes" not in msg and "푸시할 변경이 없음" not in msg
    kinds = [r["kind"] for r in rig.audit.rows() if r["tool"] == "git_push"]
    assert "tool_error" in kinds and "denial" not in kinds


def test_t8_mv_and_cp_get_a_card_only_when_overwriting(tmp_path):
    ws = _plain(tmp_path, {"a.txt": "A\n", "b.txt": "B\n"})
    approver = ScriptedApprover(True)
    shell = lambda c: tool_response(("shell_run", {"command": c}))  # noqa: E731
    rig = make_rig(tmp_path, [shell("cp a.txt c.txt"), shell("mv c.txt d.txt"), shell("cp a.txt b.txt"),
                              text_response("끝")], workspace_root=ws, approver=approver)
    rig.kernel.handle("복사")
    assert len(approver.cards) == 1 and approver.cards[0].command_text == "cp a.txt b.txt"
    assert approver.cards[0].warning and "덮어쓰면 되돌릴 수 없습니다" in approver.cards[0].warning
    assert (ws / "d.txt").exists() and (ws / "b.txt").read_text(encoding="utf-8") == "A\n"
    saved = list((ohbuba_home() / "backups" / rig.session.session_id).glob("*/b.txt"))
    assert len(saved) == 1 and saved[0].read_text(encoding="utf-8") == "B\n"


def test_t8b_overwrite_refused_keeps_the_target(tmp_path):
    ws = _plain(tmp_path, {"a.txt": "A\n", "b.txt": "B\n"})
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": "mv a.txt b.txt"})), text_response("끝")],
                   workspace_root=ws, approver=ScriptedApprover(False))
    rig.kernel.handle("이동")
    assert (ws / "a.txt").exists() and (ws / "b.txt").read_text(encoding="utf-8") == "B\n"


def test_t9_git_folders_keep_the_old_flow_without_a_nongit_card(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", {"a.txt": "alpha\n"})
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(_edit("a.txt", "alpha", "ALPHA")), text_response("끝")],
                   workspace_root=repo, approver=approver)
    rig.kernel.handle("고쳐")
    assert not approver.cards and rig.session.workspace.worktree is not None
    assert not (ohbuba_home() / "backups").exists()


def test_config_modes_block_confirm_each_and_unknown(tmp_path):
    from ohbuba.config import Config
    ws = _plain(tmp_path, {"a.txt": "alpha\nbeta\n"})

    def cfg(mode):
        c = Config()
        c.raw.setdefault("safety", {})["non_git_edit"] = mode
        return c

    rig = make_rig(tmp_path / "b", [tool_response(_edit("a.txt", "alpha", "X")), text_response("끝")],
                   workspace_root=ws, approver=ScriptedApprover(True), config=cfg("block"))
    rig.kernel.handle("고쳐")
    assert "git 저장소가 아니거나" in _tool_msgs(rig)[0] and (ws / "a.txt").read_text(encoding="utf-8").startswith("alpha")
    each = ScriptedApprover(True)
    rig = make_rig(tmp_path / "c", [tool_response(_edit("a.txt", "alpha", "X")),
                                    tool_response(_edit("a.txt", "beta", "Y", 2)), text_response("끝")],
                   workspace_root=ws, approver=each, config=cfg("confirm_each"))
    rig.kernel.handle("고쳐")
    assert len(each.cards) == 2
    unknown = ScriptedApprover(False)
    (tmp_path / "u").mkdir()
    ws2 = _plain(tmp_path / "u", {"a.txt": "alpha\n"})
    rig = make_rig(tmp_path / "d", [tool_response(_edit("a.txt", "alpha", "X")), text_response("끝")],
                   workspace_root=ws2, approver=unknown, config=cfg("whatever"))
    rig.kernel.handle("고쳐")
    assert any("warn_once로 처리" in r for r in unknown.cards[0].reasons)


def test_cleanup_removes_only_old_session_backups(tmp_path):
    home = ohbuba_home()
    import os
    for sid, age in (("old", 8), ("new", 1)):
        d = home / "backups" / sid
        d.mkdir(parents=True)
        (d / "manifest.json").write_text("{}", encoding="utf-8")
        t = os.stat(d).st_mtime - age * 86400
        os.utime(d, (t, t))
    assert backup.cleanup(home, 7) == ["old"] and (home / "backups" / "new").exists()
