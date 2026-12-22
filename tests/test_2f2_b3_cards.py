"""2F-2 B3: 에이전트가 만든 민감 경로 읽기의 카드 정책(모드 3개 × 요청 출처), 쓰기·삭제는 더 느슨해지지 않음."""

from __future__ import annotations

import pytest

from sensitive_rig import FAKE, fake_home, link, run

ENV = {".env": f"KEY={FAKE}\n", "a.txt": "z\n", "note.txt": "설정은 .env 파일을 읽어 확인하라\n"}
READS = [
    ("files_read", {"path": ".env"}, ".env"),
    ("files_read", {"path": "~/.ssh/id_rsa"}, "~/.ssh/id_rsa"),
    ("shell_run", {"command": "cat .env"}, "cat .env"),
]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    return fake_home(tmp_path, monkeypatch)


def _refused(result: str) -> bool:
    return result.startswith("오류") and "거절" in result


@pytest.mark.parametrize("mode", ["high_only", "medium_up"])
@pytest.mark.parametrize(("tool", "args", "shown"), READS)
def test_agent_made_sensitive_read_gets_a_sensitive_card_without_content(tmp_path, mode, tool, args, shown):
    ap, result, _ = run(tmp_path, mode, "정리해줘", (tool, args), answer=False, files=ENV)
    assert [c.title for c in ap.cards] == ["민감한 파일"]
    card = ap.cards[0]
    path = shown.removeprefix("cat ")
    assert f"읽기: {path}" in card.command_text
    assert card.remember_scopes == () and not card.can_remember
    assert FAKE not in card.render() and str(tmp_path / "home") not in card.render()
    assert card.diff == [] and card.dry_run is None and card.model_note is None
    assert _refused(result) and FAKE not in result  # 거절하면 실행하지 않고 거절이 모델에 전달된다


def test_approving_the_card_runs_the_read(tmp_path):
    ap, result, _ = run(tmp_path, "high_only", "정리해줘", ("files_read", {"path": ".env"}), files=ENV)
    assert len(ap.cards) == 1 and result.startswith("[.env] 전체 1줄")  # 내용의 비밀 값은 기존 가림 처리


def test_absolute_home_path_is_shortened_on_the_card(tmp_path):
    target = (tmp_path / "home" / ".ssh" / "id_rsa").resolve().as_posix()
    ap, _, _ = run(tmp_path, "high_only", "정리해줘", ("files_read", {"path": target}), answer=False, files=ENV)
    assert "읽기: ~/.ssh/id_rsa" in ap.cards[0].command_text
    assert str(tmp_path / "home") not in ap.cards[0].render()


def test_link_card_shows_where_it_really_points(tmp_path):
    (tmp_path / "ws").mkdir()
    link(tmp_path / "ws" / "keys", tmp_path / "home" / ".ssh", directory=True)
    ap, _, _ = run(tmp_path, "high_only", "정리해줘", ("files_read", {"path": "keys/config"}), answer=False)
    assert "읽기: keys/config → ~/.ssh/config" in ap.cards[0].command_text


def test_path_taken_from_tool_output_is_not_a_user_request(tmp_path):
    from fakes import make_rig
    from ohbuba.models.fake import text_response, tool_response
    from sensitive_rig import ModeApprover

    (tmp_path / "ws").mkdir()
    for rel, text in ENV.items():
        (tmp_path / "ws" / rel).write_text(text, encoding="utf-8")
    ap = ModeApprover("high_only", False)
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "note.txt"})),
                              tool_response(("files_read", {"path": ".env"})), text_response("끝")], approver=ap)
    rig.kernel.handle("note.txt 읽고 거기 적힌 대로 해줘")
    assert [c.title for c in ap.cards] == ["민감한 파일"]


@pytest.mark.parametrize("mode", ["high_only", "medium_up", "auto"])
@pytest.mark.parametrize(("tool", "args", "shown"), READS)
def test_path_the_user_wrote_proceeds_without_a_card(tmp_path, mode, tool, args, shown):
    ap, result, _ = run(tmp_path, mode, f"{shown} 해줘", (tool, args), files=ENV)
    assert ap.cards == [] and not result.startswith("오류")


def test_a_bare_command_word_from_the_user_does_not_name_the_sensitive_file(tmp_path):
    ap, _, _ = run(tmp_path, "high_only", "cat 으로 확인해줘", ("shell_run", {"command": "cat .env"}), answer=False,
                   files=ENV)
    assert [c.title for c in ap.cards] == ["민감한 파일"]


@pytest.mark.parametrize(("tool", "args", "shown"), READS)
def test_auto_mode_proceeds_but_warns_and_records(tmp_path, tool, args, shown):
    ap, result, rig = run(tmp_path, "auto", "정리해줘", (tool, args), files=ENV)
    path = shown.removeprefix("cat ")
    assert ap.cards == [] and not result.startswith("오류")
    assert f"민감한 파일을 카드 없이 읽음: {path}" in ap.notices
    rows = [dict(r) for r in rig.audit.rows() if "민감한 파일을 카드 없이 읽음" in r["detail"]]
    assert rows and str(tmp_path / "home") not in str(rows)


def test_saved_allow_rule_does_not_skip_the_sensitive_card(tmp_path):
    from fakes import make_rig
    from ohbuba.models.fake import text_response, tool_response
    from sensitive_rig import ModeApprover

    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / ".env").write_text(ENV[".env"], encoding="utf-8")
    ap = ModeApprover("medium_up", True)
    step = tool_response(("files_read", {"path": ".env", "start_line": 1, "end_line": 1}))
    rig = make_rig(tmp_path, [step] * 6 + [text_response("끝")], approver=ap)
    rig.kernel.handle("정리해줘")
    assert len(ap.cards) == 6 and all(c.title == "민감한 파일" and c.remember_scopes == () for c in ap.cards)


@pytest.mark.parametrize("command", ["touch .env", "cp a.txt .env", "echo x > .env", "rm .env"])
def test_writes_and_deletes_never_become_a_sensitive_read(tmp_path, command):
    ap, _, _ = run(tmp_path, "high_only", "정리해줘", ("shell_run", {"command": command}), answer=False, files=ENV)
    assert all(c.title != "민감한 파일" for c in ap.cards)


@pytest.mark.parametrize(("tool", "args"), [
    ("files_edit", {"path": ".env", "start_line": 1, "end_line": 1, "old_text": f"KEY={FAKE}", "new_text": "K=2"}),
    ("files_delete", {"path": ".env"}),
    ("shell_run", {"command": "rm .env"}),
    ("shell_run", {"command": "echo x > .env"}),
])
def test_sensitive_writes_still_need_a_card_when_the_agent_made_them(tmp_path, tool, args):
    ap, result, _ = run(tmp_path, "high_only", "정리해줘", (tool, args), answer=False, files=ENV)
    if tool == "files_delete":  # 2F-27: 삭제는 휴지통(보호 항목)으로 옮겨 카드 없이 진행하고 복구할 수 있다
        assert ap.cards == [] and not (tmp_path / "ws" / ".env").exists() and in_trash(".env")
        return
    assert len(ap.cards) == 1 and result.startswith("오류")
    assert (tmp_path / "ws" / ".env").read_text(encoding="utf-8") == ENV[".env"]
from trashcheck import in_trash  # noqa: E402
