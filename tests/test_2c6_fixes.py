"""2-C 시험 단계에서 찾은 문제의 수정 확인: 파일 수정 카드의 짧은 명령 줄, 20개 단위 묶음, 작업 복사본이 생겨도 같은 종류 세기, 고정 문구 제거."""

from __future__ import annotations

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.models.fake import text_response, tool_response


def _edit_call(name):
    return ("files_edit", {"path": name, "start_line": 1, "end_line": 1, "old_text": "x", "new_text": "X"})


def _rig(tmp_path, monkeypatch, steps, files, mode="medium_up"):
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", files)
    approver = ScriptedApprover(True)
    approver.approval_mode = mode
    return make_rig(tmp_path, steps, workspace_root=ws, approver=approver), approver


def test_edit_card_shows_a_short_command_line_not_the_whole_arguments(tmp_path, monkeypatch):
    old = "".join(f"l{i}\n" for i in range(120))
    call = ("files_edit", {"path": "big.txt", "start_line": 1, "end_line": 120, "old_text": old, "new_text": old.upper()})
    rig, approver = _rig(tmp_path, monkeypatch, [tool_response(call), text_response("끝")], {"big.txt": old})
    rig.kernel.handle("바꿔줘")
    card = approver.cards[0]
    assert len(card.diff) <= 40 and card.diff_more > 0 and card.command_text == "파일 수정: big.txt (1~120줄)"


def test_more_than_twenty_edits_are_asked_in_chunks_of_twenty(tmp_path, monkeypatch):
    files = {f"f{i:02d}.txt": "x\n" for i in range(25)}
    rig, approver = _rig(tmp_path, monkeypatch, [tool_response(*[_edit_call(n) for n in files]), text_response("끝")], files)
    rig.kernel.handle("고쳐줘")
    assert sorted(len(c.items) for c in approver.cards) == [5, 20]


def test_same_kind_count_survives_the_switch_to_the_work_copy(tmp_path, monkeypatch):
    files = {f"{n}.txt": "x\n" for n in "abcd"}
    steps = [tool_response(_edit_call(n)) for n in files] + [text_response("끝")]
    rig, approver = _rig(tmp_path, monkeypatch, steps, files)
    rig.kernel.handle("고쳐줘")
    assert [c.can_remember for c in approver.cards] == [False, False, False, True]


def test_reasons_do_not_claim_the_user_asked_for_agent_made_actions(tmp_path, monkeypatch):
    files = {"build/o.txt": "x\n"}
    rig, approver = _rig(tmp_path, monkeypatch, [tool_response(("files_delete", {"path": "build/o.txt"})), text_response("끝")], files,
                         mode="high_only")
    rig.kernel.handle("정리해줘")
    assert "사용자가 파일 삭제를 요청했습니다" not in approver.cards[0].render()


def test_limit_settings_can_be_changed_by_words_when_the_value_is_in_the_users_message(tmp_path, monkeypatch):
    from ohbuba.config import load_config
    from ohbuba.models.fake import tool_response as tr

    def ask(value, message):
        call = ("ohbuba_command", {"command": "설정 바꾸기", "args": {"name": "실행시간한도", "value": value}, "user_quote": message})
        rig, approver = _rig(tmp_path / f"v{value}", monkeypatch, [tr(call), text_response("끝")], {"a.txt": "x\n"}, mode="high_only")
        rig.kernel.handle(message)
        text = " ".join(str(m["content"]) for m in rig.session.conversation if m["role"] == "tool")
        return approver, text

    approver, text = ask("20", "실행 시간 한도를 20분으로 바꿔줘")
    assert approver.cards == [] and "20" in text and "되돌리려면" in text and load_config().raw["limits"]["hard_max_minutes"] == 20
    _, text = ask("30", "실행 시간 한도를 30분으로 바꿔줘")  # 25분 상한을 넘기는 값은 받지 않는다
    assert "올바르지 않" in text or "오류" in text
    assert load_config().raw["limits"]["hard_max_minutes"] == 20
