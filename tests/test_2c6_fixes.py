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
    # 2F-27: 삭제는 휴지통으로 옮겨 카드가 없다. 사용자 요청이라고 주장하는 문구도 없다
    assert approver.cards == [] and in_trash("o.txt")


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
    assert approver.cards == [] and "20" in text and "되돌리려면" in text and load_config().raw["run_time_limit_min"] == 20
    _, text = ask("91", "실행 시간 한도를 91분으로 바꿔줘")  # 연장 상한(90분)을 넘기는 값은 받지 않는다
    assert "올바르지 않" in text or "오류" in text
    assert load_config().raw["run_time_limit_min"] == 20


def test_word_setting_change_notice_carries_the_undo_line_for_the_button(tmp_path, monkeypatch):
    from ohbuba.models.fake import tool_response as tr

    seen: list[tuple[str, str | None]] = []
    message = "자세히를 켜기로 바꿔줘"
    call = ("ohbuba_command", {"command": "설정 바꾸기", "args": {"name": "자세히", "value": "켜기"}, "user_quote": message})
    rig, approver = _rig(tmp_path, monkeypatch, [tr(call), text_response("끝")], {"a.txt": "x\n"}, mode="high_only")
    approver.notify = lambda text, channel=None, *, undo=None: seen.append((text, undo))
    rig.kernel.handle(message)
    assert seen and seen[0][1] is not None and seen[0][1].startswith("/설정 자세히 ")


def test_web_notice_with_an_undo_line_becomes_an_item_with_the_button_data():
    from ohbuba.gateway.cards import ApprovalPolicy
    from ohbuba.gateway.events import PROGRESS, Event
    from ohbuba.gateway.web.adapter import WebAdapter

    adapter = WebAdapter(ApprovalPolicy())
    seen: list[tuple] = []
    adapter._emit = lambda kind, data, **kw: seen.append((kind, data))
    adapter.send(Event(PROGRESS, "s", "web", payload={"text": "바꿨습니다", "persist": True, "undo": "/설정 자세히 끄기"}))
    adapter.send(Event(PROGRESS, "s", "web", payload={"text": "바꿨습니다", "persist": True, "undo": "아무 글"}))  # 슬래시가 아니면 버튼 데이터를 싣지 않는다
    assert seen[0][1]["undo"] == "/설정 자세히 끄기" and "undo" not in seen[1][1]


def test_scope_badge_in_the_page_releases_with_one_click_and_no_confirm():
    from pathlib import Path

    js = Path("src/ohbuba/gateway/web/static/app.js").read_text(encoding="utf-8")
    html = Path("src/ohbuba/gateway/web/static/index.html").read_text(encoding="utf-8")
    assert 'id="scope-badge"' in html and "해제" in js
    body = js[js.index('$("scope-badge").onclick'):][:260]
    assert "confirm(" not in body and 'preset: ""' in body


def test_shell_can_read_but_not_change_the_settings_file_in_every_mode(tmp_path, monkeypatch):
    from ohbuba.config import ohbuba_home
    from ohbuba.models.fake import tool_response as tr

    (ohbuba_home()).mkdir(parents=True, exist_ok=True)
    (ohbuba_home() / "config.yaml").write_text("approvals:\n  mode: high_only\n", encoding="utf-8")
    for mode in ("high_only", "medium_up", "auto"):
        call = ("shell_run", {"command": f"cat {ohbuba_home() / 'config.yaml'}"})
        rig, approver = _rig(tmp_path / mode, monkeypatch, [tr(call), text_response("끝")], {"a.txt": "x\n"}, mode=mode)
        rig.kernel.handle("정리해줘")
        text = " ".join(str(m["content"]) for m in rig.session.conversation if m["role"] == "tool")
        assert "mode: high_only" in text, mode  # 읽기는 설정 변경이 아니다(2026-12-26 사용자 결정)
        write = ("shell_run", {"command": f"echo x >> {ohbuba_home() / 'config.yaml'}"})
        rig, approver = _rig(tmp_path / f"w-{mode}", monkeypatch, [tr(write), text_response("끝")], {"a.txt": "x\n"}, mode=mode)
        rig.kernel.handle("정리해줘")
        assert (ohbuba_home() / "config.yaml").read_text(encoding="utf-8") == "approvals:\n  mode: high_only\n", mode


def _delete_calls(n):
    return [("files_delete", {"path": f"logs/f{i}.tmp"}) for i in range(n)]


def test_delete_batch_card_lets_the_user_leave_items_out_and_the_model_hears_a_refusal(tmp_path, monkeypatch):
    files = {f"logs/f{i}.tmp": "x\n" for i in range(3)} | {"a.txt": "x\n"}
    rig, approver = _rig(tmp_path, monkeypatch, [tool_response(*_delete_calls(3)), text_response("끝")], files, mode="high_only")
    approver.take_choice = lambda cid: {"excluded": [1]}
    rig.kernel.handle("임시 파일을 정리해줘")
    # 2F-27: 묶음 삭제 카드가 없어 항목을 뺄 수도 없다. 셋 모두 휴지통으로 옮겨 복구 가능하다
    assert approver.cards == []
    work = rig.session.workspace.primary
    assert all(not (work / "logs" / f"f{i}.tmp").exists() and in_trash(f"f{i}.tmp") for i in range(3))
    text = " ".join(str(m["content"]) for m in rig.session.conversation if m["role"] == "tool")
    assert "묶음 카드에서 뺐습니다" not in text and text.count("휴지통으로 옮겼습니다") == 3  # 2F-27


def test_auto_mode_does_not_batch_agent_made_deletes_into_a_card(tmp_path, monkeypatch):
    files = {f"logs/f{i}.tmp": "x\n" for i in range(3)} | {"a.txt": "x\n"}
    rig, approver = _rig(tmp_path, monkeypatch, [tool_response(*_delete_calls(3)), text_response("끝")], files, mode="auto")
    notes: list[str] = []
    approver.notice = lambda text, **kw: notes.append(text) or True
    rig.kernel.handle("임시 파일을 정리해줘")
    assert approver.cards == [] and len(notes) == 3
from trashcheck import in_trash  # noqa: E402
