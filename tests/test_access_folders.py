"""접근 폴더(`policy.folders`): 더할 수 없는 곳, 읽기만과 쓰기, 링크 탈출, 웹 화면 API.

임시 HOME과 OHBUBA_HOME(conftest), 가짜 모델, 이 시험이 띄운 웹 서버만 쓴다.
"""

from __future__ import annotations

import json
import os
import sys

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo
from ohbuba import folders
from ohbuba.config import load_config
from ohbuba.errors import ToolError
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.backup import restore
from ohbuba.safety.scope import is_protected_key
from ohbuba.tools.workspace import Workspace

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

posix_links = pytest.mark.skipif(sys.platform == "win32", reason="심볼릭 링크 만들기에 권한이 필요함")


@pytest.fixture(autouse=True)
def no_folders():
    folders.activate(())
    yield
    folders.activate(())


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.setenv("USERPROFILE", str(path))
    return path


@pytest.fixture
def extra(tmp_path, monkeypatch):
    # Windows의 임시 폴더는 홈의 AppData 아래라 거부 대상이다. 홈을 따로 두어 시험이 놓인 위치에 기대지 않게 한다
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "fakehome"))
    path = tmp_path / "research"
    path.mkdir()
    (path / "note.txt").write_text("조사 내용\n", encoding="utf-8")
    return path.resolve()


def grant(path, write=False):
    folders.activate([folders.Folder(str(path), write)])


def run_calls(tmp_path, *calls, approver=None):
    approver = approver or ScriptedApprover(False)
    steps = [tool_response(call) for call in calls] + [text_response("끝")]
    rig = make_rig(tmp_path, steps, approver=approver)
    rig.kernel.handle("부탁해")
    shown = "\n".join(str(m.get("content")) for m in rig.session.conversation if m.get("role") == "tool")
    return rig, approver, shown


def edit(path, old, new, start=1, end=1):
    return ("files_edit", {"path": str(path), "start_line": start, "end_line": end, "old_text": old, "new_text": new})


# ------------------------------------------------------------ 더할 수 없는 곳
@pytest.mark.parametrize("name", ["", ".ssh", ".ssh/keys", ".ohbuba", ".config", ".config/gh", ".aws", ".claude",
                                  "Library", "Library/Keychains", "AppData/Roaming"])
def test_home_and_secret_places_are_refused(home, name):
    target = home / name if name else home
    target.mkdir(parents=True, exist_ok=True)
    assert folders.refusal(str(target))


def test_root_parent_of_home_state_folder_and_relative_paths_are_refused(home, ohbuba_home):
    ohbuba_home.mkdir(parents=True, exist_ok=True)
    for raw in [os.path.abspath(os.sep), str(home.parent), str(ohbuba_home), "~", "docs", "", str(home / "없음")]:
        assert folders.refusal(raw), raw


@posix_links
def test_a_link_or_dotdot_to_home_is_refused(home, tmp_path):
    (tmp_path / "link").symlink_to(home)
    (home / "docs").mkdir()
    assert folders.refusal(str(tmp_path / "link"))
    assert folders.refusal(str(home / "docs" / ".."))


def test_an_ordinary_folder_is_accepted_and_the_install_folder_is_read_only(home):
    (home / "Documents").mkdir()
    assert folders.refusal(str(home / "Documents"), write=True) is None
    install = folders.install_root()
    assert folders.refusal(str(install), write=True)


def test_hand_edited_values_that_are_refused_are_dropped(home, extra):
    (home / ".ssh").mkdir()
    parsed = folders.parse([{"path": str(home / ".ssh")}, {"path": str(extra), "write": "yes"}, "x", {"path": 3}])
    assert parsed == (folders.Folder(str(extra), False),)


# ------------------------------------------------------------ 파일 도구
def test_without_a_grant_an_outside_read_still_asks(tmp_path, extra):
    _rig, approver, shown = run_calls(tmp_path, ("files_read", {"path": str(extra / "note.txt")}))
    assert len(approver.cards) == 1 and "조사 내용" not in shown


def test_a_granted_folder_is_read_and_searched_without_a_card(tmp_path, extra):
    grant(extra)
    rig, approver, shown = run_calls(tmp_path, ("files_read", {"path": str(extra / "note.txt")}),
                                     ("files_search", {"pattern": "조사", "path": str(extra)}))
    assert approver.cards == [] and shown.count("조사 내용") == 2
    assert str(extra.name) in rig.session.system_prompt and "읽기만" in rig.session.system_prompt


def test_a_secret_file_inside_a_granted_folder_still_asks(tmp_path, extra):
    (extra / ".env").write_text("A=1\n", encoding="utf-8")
    grant(extra)
    _rig, approver, _shown = run_calls(tmp_path, ("files_read", {"path": str(extra / ".env")}))
    assert len(approver.cards) == 1


@posix_links
def test_a_link_inside_a_granted_folder_does_not_widen_it(tmp_path, extra):
    other = tmp_path / "other"
    other.mkdir()
    (other / "far.txt").write_text("밖 내용\n", encoding="utf-8")
    (extra / "out").symlink_to(other)
    grant(extra)
    _rig, approver, shown = run_calls(tmp_path, ("files_read", {"path": str(extra / "out" / "far.txt")}),
                                      ("files_read", {"path": str(extra / ".." / "other" / "far.txt")}))
    assert len(approver.cards) == 2 and "밖 내용" not in shown


def test_a_read_only_folder_refuses_edit_and_delete_without_a_card(tmp_path, extra):
    grant(extra)
    _rig, approver, shown = run_calls(tmp_path, edit(extra / "note.txt", "조사 내용", "바뀜"),
                                      ("files_delete", {"path": str(extra / "note.txt")}))
    assert approver.cards == [] and shown.count("읽기만 허용한") == 2
    assert (extra / "note.txt").read_text(encoding="utf-8") == "조사 내용\n"


def test_a_writable_folder_edit_asks_backs_up_and_can_be_restored(tmp_path, extra, ohbuba_home):
    grant(extra, write=True)
    rig, approver, _shown = run_calls(tmp_path, edit(extra / "note.txt", "조사 내용", "바뀜"),
                                      approver=ScriptedApprover(True))
    assert len(approver.cards) == 1
    assert (extra / "note.txt").read_text(encoding="utf-8") == "바뀜\n"
    assert "복원한 파일 1개" in restore(ohbuba_home, rig.session.session_id)
    assert (extra / "note.txt").read_text(encoding="utf-8") == "조사 내용\n"


def test_a_refused_card_leaves_the_writable_file_unchanged(tmp_path, extra):
    grant(extra, write=True)
    _rig, approver, _shown = run_calls(tmp_path, edit(extra / "note.txt", "조사 내용", "바뀜"))
    assert len(approver.cards) == 1
    assert (extra / "note.txt").read_text(encoding="utf-8") == "조사 내용\n"


def test_the_git_folder_of_a_writable_folder_is_not_written(tmp_path, extra):
    (extra / ".git" / "hooks").mkdir(parents=True)
    grant(extra, write=True)
    hook = extra / ".git" / "hooks" / "pre-commit"
    run_calls(tmp_path, edit(hook, "", "echo x", start=1, end=0), approver=ScriptedApprover(True))
    assert not hook.exists()


def test_delete_in_a_writable_folder_goes_to_the_trash(tmp_path, extra, ohbuba_home):
    grant(extra, write=True)
    _rig, _approver, shown = run_calls(tmp_path, ("files_delete", {"path": str(extra / "note.txt")}),
                                       approver=ScriptedApprover(True))
    assert not (extra / "note.txt").exists() and "휴지통" in shown


def test_the_setting_is_protected():
    assert is_protected_key("policy.folders")


# ------------------------------------------------------------ 웹 화면 API
@pytest.fixture
def stack(tmp_path, ohbuba_home, monkeypatch):
    from test_usability import _close, _stack

    s = _stack(tmp_path, ohbuba_home, [], monkeypatch, telegram=False)
    s.token = json.loads(s.req("GET", "/api/connections")[1])["csrf"]
    yield s
    _close(s)


def _post(s, body, csrf):
    resp, raw = s.req("POST", "/api/folders", {**body, "csrf": csrf})
    return resp.status, json.loads(raw) if resp.status != 403 else {}


def test_web_add_write_remove_and_it_applies_at_once(stack, extra):
    status, data = _post(stack, {"op": "add", "path": str(extra)}, stack.token)
    assert status == 200 and data["folders"][0]["write"] is False and data["warning"]
    assert folders.active() == (folders.Folder(str(extra), False),)
    assert load_config().raw["policy"]["folders"] == [{"path": str(extra), "write": False}]
    assert _post(stack, {"op": "write", "path": str(extra), "write": True}, stack.token)[1]["folders"][0]["write"] is True
    assert _post(stack, {"op": "remove", "path": str(extra)}, stack.token)[1]["folders"] == []
    assert folders.active() == ()


@pytest.mark.parametrize("csrf", [None, "wrong-value"])
def test_web_change_without_the_csrf_value_is_refused(stack, extra, csrf):
    assert _post(stack, {"op": "add", "path": str(extra)}, csrf)[0] == 403
    assert folders.active() == ()


def test_web_add_of_a_secret_place_is_refused(stack, ohbuba_home):
    status, data = _post(stack, {"op": "add", "path": str(ohbuba_home)}, stack.token)
    assert status == 400 and data["error"] and folders.active() == ()


def test_with_a_git_workspace_the_folder_is_edited_in_place_and_no_worktree_is_made(tmp_path, extra):
    make_repo(tmp_path / "ws", {"a.txt": "a\n"})
    grant(extra, write=True)
    rig, approver, _shown = run_calls(tmp_path, edit(extra / "note.txt", "조사 내용", "바뀜"),
                                      edit(extra / "note.txt", "바뀜", "또 바뀜"), approver=ScriptedApprover(True))
    assert len(approver.cards) == 1  # warn_once: 두 번째 수정은 다시 묻지 않는다
    assert (extra / "note.txt").read_text(encoding="utf-8") == "또 바뀜\n"
    assert rig.session.workspace.worktree is None


def test_telegram_reads_keep_their_own_folder_rule(tmp_path, extra):
    grant(extra)
    steps = [tool_response(("files_read", {"path": str(extra / "note.txt")})), text_response("끝")]
    rig = make_rig(tmp_path, steps, approver=ScriptedApprover(True))
    rig.kernel._gate._channel_fn = lambda: "telegram"
    rig.kernel.handle("부탁해")
    assert "조사 내용" not in str(rig.session.conversation)


def test_the_saved_list_is_loaded_at_start(extra):
    folders.change("add", str(extra))
    folders.activate(())
    folders.load(load_config())
    assert folders.active() == (folders.Folder(str(extra), False),)


def test_the_workspace_itself_refuses_a_write_to_a_read_only_folder(tmp_path, extra):
    (tmp_path / "ws").mkdir()
    ws = Workspace([tmp_path / "ws"])
    grant(extra)
    assert ws.resolve(str(extra / "note.txt"), extra="read") == extra / "note.txt"
    for kwargs in ({"extra": "write"}, {}):  # 쓰기 도구, 그리고 접근 폴더를 받지 않는 도구(보내기, git 등)
        with pytest.raises(ToolError):
            ws.resolve(str(extra / "note.txt"), **kwargs)
