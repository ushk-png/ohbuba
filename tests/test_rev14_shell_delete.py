"""Rev 1.4 F2: 셸의 삭제·파괴 명령은 작업 공간 안에서도 확인 카드를 띄운다."""

from __future__ import annotations

import json

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import shellrisk
from ohbuba.safety.approval import Card

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

WS = "/work/proj"
HOME = "/home/u"


def cats(command, shell="posix", created=frozenset()):
    return {r.category for r in shellrisk.assess(command, shell=shell, workspace=WS, home=HOME, created=created)}


@pytest.mark.parametrize("command,shell", [
    ("rm a.txt", "posix"), ("rm -rf build", "posix"), ("rm *.tmp", "posix"), ("rmdir x", "posix"),
    ("unlink a", "posix"), ("shred a", "posix"), ("del a.txt", "powershell"), ("erase a.txt", "powershell"),
    ("rd x", "powershell"), ("Remove-Item a.txt", "powershell"), ("ri a.txt", "powershell"),
    ('find . -name "*.tmp" -delete', "posix"), ("find . -name '*.o' -exec rm {} +", "posix"),
    ("git clean -fd", "posix"), ("git reset --hard", "posix"), ("git reset --hard HEAD~1", "posix"),
    ("git checkout -- .", "posix"), ("git -C sub clean -fdx", "posix"),
    ("rm a;rm b", "posix"), ("echo x && rm a", "posix"), ("ls | xargs rm", "posix"),
    ("bash -c 'rm a'", "posix"), ("eval 'rm a'", "posix"), ("sudo rm a", "posix"), ("env rm a", "posix"),
    ("rm 'a b.txt'", "posix"), ('rm "a;b.txt"', "posix"), ("\\rm a", "posix"), ("/bin/rm a", "posix"),
    ("echo $(rm a)", "posix"),
])
def test_destructive_commands_get_a_card(command, shell):
    got = cats(command, shell)
    assert got & {"delete", "delete_outside"}, command


@pytest.mark.parametrize("command", [
    "ls", "cat a.txt", "mkdir x", "git status", "git clean -n", "git clean --dry-run", "git reset --soft HEAD~1",
    "git checkout main", "echo rm a", "echo 'rm -rf x' > notes.txt",
])
def test_ordinary_commands_have_no_delete_card(command):
    assert "delete" not in cats(command)


def test_home_notations_stay_outside_deletes():
    assert "delete_outside" in cats("rm -rf $HOME/x") and "delete_outside" in cats("rm -rf ~/x")


def test_session_created_files_are_exempt_but_only_exactly():
    made = frozenset({"out/a.txt", "b.txt"})
    assert cats("rm b.txt", created=made) == set()
    assert cats("rm ./out/a.txt b.txt", created=made) == set()
    assert cats("rm /work/proj/b.txt", created=made) == set()
    assert "delete" in cats("rm b.txt c.txt", created=made)  # 하나라도 만든 파일이 아니면 카드
    assert "delete" in cats("rm *.txt", created=made)
    assert "delete" in cats("rm -rf out", created=made)
    assert "delete" in cats("rm b.txt; rm c.txt", created=made)
    assert "delete" in cats("bash -c 'rm c.txt'", created=made)
    assert cats("rm b.txt") == {"delete"}  # 면제를 끈 것과 같다(created 없음)


def test_target_summary_lists_count_and_first_five(tmp_path):
    for i in range(7):
        (tmp_path / f"f{i}.tmp").write_text("x", encoding="utf-8")
    (tmp_path / "keep.txt").write_text("x", encoding="utf-8")
    ws = tmp_path.as_posix()
    text = shellrisk.describe_delete_targets("rm *.tmp", shell="posix", workspace=ws, home=HOME)
    assert "대상 7개" in text and "f0.tmp" in text and "f4.tmp" in text and "f5.tmp" not in text and "keep" not in text
    sub = tmp_path / "d"
    (sub / "e").mkdir(parents=True)
    (sub / "e" / "x.txt").write_text("x", encoding="utf-8")
    assert "대상 1개: d/e/x.txt" in shellrisk.describe_delete_targets("rm -rf d", shell="posix", workspace=ws, home=HOME)
    assert shellrisk.describe_delete_targets("rm keep.txt", shell="posix", workspace=ws, home=HOME) is None
    assert shellrisk.describe_delete_targets("git clean -fd", shell="posix", workspace=ws, home=HOME) == "대상 미확인"
    assert shellrisk.describe_delete_targets('find . -delete', shell="posix", workspace=ws, home=HOME) == "대상 미확인"


def _rig(tmp_path, monkeypatch, steps, approver, exempt=True):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", {"keep.txt": "k\n", "old.tmp": "o\n"})
    from ohbuba.config import Config

    cfg = Config()
    cfg.raw.setdefault("tools", {}).setdefault("shell", {})["delete_exempt_session_created"] = exempt
    return make_rig(tmp_path, steps, workspace_root=repo, approver=approver, config=cfg)


def test_card_shows_exact_command_and_reject_means_not_executed(tmp_path, monkeypatch):
    approver = ScriptedApprover(False)
    rig = _rig(tmp_path, monkeypatch, [
        tool_response(("shell_run", {"command": "rm old.tmp"})), text_response("안 지웠습니다")], approver)
    rig.kernel.handle("old.tmp 지워줘")
    assert len(approver.cards) == 1
    card: Card = approver.cards[0]
    assert card.command_text == "rm old.tmp" and card.risk == "high"
    assert (rig.workspace_root / "old.tmp").exists()  # 원본은 건드리지 않았다
    kinds = {r["kind"] for r in rig.audit.rows() if r["tool"] == "shell_run"}
    assert "denial" in kinds and "result" not in kinds


def test_exempt_for_own_file_and_off_switch(tmp_path, monkeypatch):
    make = ("files_edit", {"path": "tmp_out.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "x\n"})
    rm = ("shell_run", {"command": "rm tmp_out.txt"})
    approver = ScriptedApprover(True)
    rig = _rig(tmp_path, monkeypatch, [tool_response(make), tool_response(rm), text_response("끝")], approver)
    rig.kernel.handle("임시 파일 만들고 지워")
    assert not [c for c in approver.cards if c.tool == "shell_run"]  # 내가 만든 파일은 카드 없음
    off = ScriptedApprover(True)
    rig2 = _rig(tmp_path / "off", monkeypatch, [tool_response(make), tool_response(rm), text_response("끝")], off,
                exempt=False)
    rig2.kernel.handle("임시 파일 만들고 지워")
    assert [c for c in off.cards if c.tool == "shell_run"]
    assert json.dumps(off.cards[-1].reasons, ensure_ascii=False)
