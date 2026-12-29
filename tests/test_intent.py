"""작업 설계서 2단계: 이해 기록. 가짜 모델 시험은 코드가 받은 기록을 바르게 다루는지만 본다
(실제 모델이 잘 적고 잘 나누는지는 확인하지 않는다)."""

from __future__ import annotations

import json
import sqlite3
import threading

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import Config
from ohbuba.kernel import contract_hooks, intent, intent_hooks
from ohbuba.kernel.work_contract import Requirement
from ohbuba.models.fake import text_response, tool_response
from test_integration import wait_for
from test_midrun_apply import HookModel, _make_gw, _rig_with_gw, _run_turn_via_gw, _user_event


def item(goal: str, type_: str = "고치기", **extra):
    return {"goal": goal, "type": type_, **extra}


def args(*items, relation: str = "새 일", guesses=()):
    return {"relation": relation, "items": list(items), "guesses": list(guesses)}


def line(*items, relation: str = "새 일") -> str:
    return "@@intent " + json.dumps(args(*items, relation=relation), ensure_ascii=False)


def config(enabled: bool = True) -> Config:
    raw = Config().raw
    raw["intent"]["enabled"] = enabled
    return Config(raw=raw)


def rows(rig, table):
    return intent_hooks.store(rig.kernel).rows(table)


def tool_messages(rig):
    return [str(m["content"]) for m in rig.session.conversation if m["role"] == "tool"]


def names(request):
    return [t["function"]["name"] for t in request.tools]


# ------------------------------------------------------------------ 숨은 줄과 입력 읽기
def test_only_the_last_line_is_hidden():
    assert intent.split_hidden("답입니다.\n@@intent {\"a\": 1}\n") == ("답입니다.", '{"a": 1}')
    assert intent.split_hidden("@@intent {}") == ("", "{}")


@pytest.mark.parametrize("text", [
    "@@intent {}\n그 뒤에 글이 더 있음", "본문 @@intent {}", "@@intentions 목록", "답입니다.", "",
])
def test_text_that_does_not_end_with_the_mark_is_untouched(text):
    assert intent.split_hidden(text) == (text, None)


def test_parse_keeps_known_values_and_numbers_types():
    parsed = intent.parse(args(item("로그인 고치기"), item("노트 앱 비교", "조사·비교", fix_item=True)))
    assert [i["type"] for i in parsed["items"]] == [7, 2]
    assert parsed["items"][1]["fix_item"] is None


@pytest.mark.parametrize("bad", ["{깨진", "[1]", json.dumps({"relation": "모름"}), None])
def test_parse_rejects_what_it_cannot_read(bad):
    assert intent.parse(bad) is None


def test_type_numbers_are_fixed():
    assert intent.TYPES == ("미정", "바로 답", "조사·비교", "판단·검토", "원인 찾기", "글 가공", "만들기", "고치기", "실행·정리")


# ------------------------------------------------------------------ 기준 1·2: 호출 수와 화면
def test_record_with_the_first_tool_call_adds_no_model_call_no_card_and_no_count(tmp_path):
    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [
        tool_response(("intent_set", args(item("목록 보기", "실행·정리"))), ("files_search", {"pattern": "x"})),
        text_response("없습니다."),
    ], approver=approver)
    rig.kernel.handle("x가 있는지 찾아줘")
    assert len(rig.model.requests) == 2 and approver.cards == []
    assert rig.observer.rows("tool_calls", name="intent_set") == []
    assert [r["tool_calls"] for r in rig.observer.rows("calls")] == [1, 0]
    assert rows(rig, "intent_items")[0]["type"] == 8
    record = rows(rig, "intent_records")[0]
    assert (record["path"], record["relation"], record["start_kind"], record["procedure"], record["scale"]) == (
        "tool", "새 일", "대화", "임시", "짧음")
    assert record["config_no"] == 1


def test_hidden_line_stays_in_the_context_and_nowhere_else(tmp_path):
    answer = "즉답입니다.\n" + line(item("뜻 설명", "바로 답"))
    rig = make_rig(tmp_path, [text_response(answer), text_response("둘째 답")])
    rig.kernel.handle("이 오류 무슨 뜻이야?")
    shown = rig.sink.responses[-1]
    assert shown.text.startswith("즉답입니다.") and "@@intent" not in shown.text
    log = rig.kernel._session_log.messages_of(rig.session.conversation_id)
    assert log and all("@@intent" not in str(m) for m in log)
    assert "@@intent" not in rig.kernel._previous_answer()
    assert any("@@intent" in str(m.get("content")) for m in rig.session.conversation if m["role"] == "assistant")
    assert rows(rig, "intent_records")[0]["path"] == "line"
    assert len(rig.model.requests) == 1
    rig.kernel.handle("고마워")
    assert "@@intent" in json.dumps(rig.model.requests[-1].messages, ensure_ascii=False)  # 다음 호출에는 원문 그대로


def test_hidden_line_is_not_shown_before_the_first_tool(tmp_path):
    seen: list[str] = []

    class Ack(ScriptedApprover):
        def ack_event(self, text):
            seen.append(text)

    first = tool_response(("files_search", {"pattern": "x"}))
    first = type(first)(text="찾아보겠습니다.\n" + line(item("찾기")), tool_calls=first.tool_calls, usage=first.usage,
                        finish_reason=first.finish_reason)
    rig = make_rig(tmp_path, [first, text_response("끝")], approver=Ack())
    rig.kernel.handle("x 찾아줘")
    assert seen and all("@@intent" not in s for s in seen)


@pytest.mark.parametrize("bad", ["@@intent {깨진", "@@intent", "@@intent " + json.dumps({"relation": "아무거나"})])
def test_a_broken_line_is_hidden_and_the_work_ends(tmp_path, bad):
    rig = make_rig(tmp_path, [text_response("답입니다.\n" + bad)])
    rig.kernel.handle("뭐야?")
    assert rig.sink.responses[-1].outcome == "answer" and "@@intent" not in rig.sink.responses[-1].text
    assert rows(rig, "intent_records")[0]["path"] == "none" and rows(rig, "intent_items") == []


def test_when_off_the_line_is_left_as_written(tmp_path):
    rig = make_rig(tmp_path, [text_response("답\n@@intent {}")], config=config(False))
    rig.kernel.handle("뭐야?")
    assert "@@intent" in rig.sink.responses[-1].text
    assert "intent_set" not in names(rig.model.requests[0]) and "이해 기록" not in rig.session.system_prompt


# ------------------------------------------------------------------ 기준 3: 섞인 요청
def test_two_requests_leave_two_items(tmp_path):
    rig = make_rig(tmp_path, [
        text_response("네.\n" + line(item("로그인 고치기"), item("노트 앱 비교", "조사·비교")))])
    rig.kernel.handle("로그인 고치고, 노트 앱도 비교해 줘")
    assert [r["goal"] for r in rows(rig, "intent_items")] == ["로그인 고치기", "노트 앱 비교"]
    assert [(r.text, r.order, r.intent) for r in rig.session.requirements] == [
        ("로그인 고치기", 1, True), ("노트 앱 비교", 2, True)]
    view = intent_hooks.view(rig.kernel)
    assert [i["type"] for i in view["items"]] == [7, 2] and view["show_list"] is False


def test_three_items_show_the_list(tmp_path):
    rig = make_rig(tmp_path, [text_response("네.\n" + line(item("가"), item("나"), item("다")))])
    rig.kernel.handle("가, 나, 다 해줘")
    assert intent_hooks.view(rig.kernel)["show_list"] is True


# ------------------------------------------------------------------ 이해 기록 항목은 일반 요구사항이 아니다
def test_intent_items_change_neither_model_calls_nor_answer_text(tmp_path):
    def script(extra: str):
        return [tool_response(("files_search", {"pattern": "x"})), text_response("다 찾았습니다. 더 볼까요?" + extra)]

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    on = make_rig(tmp_path / "a", script("\n" + line(item("가"), item("나"), item("다"))))
    off = make_rig(tmp_path / "b", script(""), config=config(False))
    for rig in (on, off):
        rig.kernel.handle("가, 나, 다를 찾아줘")
    assert len(on.model.requests) == len(off.model.requests) == 2
    assert on.sink.responses[-1].text == off.sink.responses[-1].text
    assert on.kernel.status_info().requirements == () and on.session.plan_status == "open"
    assert len(on.session.requirements) == 3 and contract_hooks.carry_state(on.kernel) == ""


def test_general_requirements_are_not_replaced_by_intent_items(tmp_path):
    rig = make_rig(tmp_path, [text_response("네.\n" + line(item("가")))])
    rig.session.requirements = (Requirement(1, "사용자 제출물", "done", "a.txt"),)
    rig.kernel.handle("이어서")
    assert [r.text for r in rig.session.requirements] == ["사용자 제출물"]
    assert "사용자 제출물" in rig.sink.responses[-1].text  # 일반 항목은 지금처럼 대조표에 나온다


def test_old_requirements_without_a_mark_are_general():
    assert Requirement(1, "옛 항목").intent is False


def test_compaction_keeps_intent_items():
    from ohbuba.kernel.compact import fill_missing

    summary, added = fill_missing("요약", [("요구사항", "로그인 고치기")])
    assert added == 1 and "로그인 고치기" in summary


# ------------------------------------------------------------------ 3. 빠졌을 때
@pytest.mark.intent_reminder
def test_first_write_without_a_record_is_returned_once_then_runs(tmp_path):
    write = ("shell_run", {"command": "touch made.txt"})
    rig = make_rig(tmp_path, [tool_response(write), tool_response(write), text_response("끝")],
                   approver=ScriptedApprover(True))
    rig.kernel.handle("파일 만들어")
    assert (rig.workspace_root / "made.txt").exists()
    assert tool_messages(rig)[0] == intent_hooks.REMINDER_TEXT
    record = rows(rig, "intent_records")[0]
    assert record["reminded"] == 1 and record["path"] == "none"
    assert len(rig.observer.rows("tool_calls", name="shell_run")) == 1
    assert len(rig.observer.rows("events", kind="intent_reminder")) == 1


@pytest.mark.intent_reminder
@pytest.mark.parametrize("first", [
    [("files_search", {"pattern": "x"})],
    [("shell_run", {"command": "ls"})],
])
def test_reads_are_not_held(tmp_path, first):
    rig = make_rig(tmp_path, [tool_response(*first), text_response("끝")])
    rig.kernel._gate._shell = "posix"  # 읽기 전용 셸 명령은 posix에서만 가릴 수 있다
    rig.kernel.handle("찾아줘")
    assert intent_hooks.REMINDER_TEXT not in tool_messages(rig)


@pytest.mark.intent_reminder
def test_on_windows_shells_any_command_counts_as_a_write(tmp_path):
    """PowerShell에서는 읽기 전용을 가릴 수 없어(게이트도 같다) 첫 셸 명령을 한 번 되돌린다."""
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": "ls"})), text_response("끝")])
    rig.kernel._gate._shell = "powershell"
    rig.kernel.handle("찾아줘")
    assert tool_messages(rig)[0] == intent_hooks.REMINDER_TEXT


@pytest.mark.intent_reminder
def test_a_record_in_the_same_response_means_no_reminder(tmp_path):
    rig = make_rig(tmp_path, [
        tool_response(("shell_run", {"command": "touch made.txt"}), ("intent_set", args(item("만들기", "만들기")))),
        text_response("끝")], approver=ScriptedApprover(True))
    rig.kernel.handle("파일 만들어")
    assert (rig.workspace_root / "made.txt").exists() and intent_hooks.REMINDER_TEXT not in tool_messages(rig)


@pytest.mark.intent_reminder
def test_off_never_holds(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": "touch made.txt"})), text_response("끝")],
                   approver=ScriptedApprover(True), config=config(False))
    rig.kernel.handle("파일 만들어")
    assert (rig.workspace_root / "made.txt").exists()


def test_a_broken_intent_call_does_not_stop_the_work(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("intent_set", "{깨진"), ("files_search", {"pattern": "x"})),
                              text_response("끝")])
    rig.kernel.handle("찾아줘")
    assert rig.sink.responses[-1].outcome == "answer"


# ------------------------------------------------------------------ 4. 정정, 사용자 손
def test_a_correction_edits_the_record_and_marks_the_old_one(tmp_path):
    rig = make_rig(tmp_path, [
        text_response("네\n" + line(item("A 고치기"), item("B 비교", "조사·비교"))),
        text_response("네\n" + line(item("A의 로그만 고치기", fix_item=1), relation="정정"))])
    rig.kernel.handle("A 고치고 B 비교해")
    rig.kernel.handle("아니, A는 로그만")
    saved = rows(rig, "intent_items")
    assert [(r["no"], r["goal"], r["changed"]) for r in saved] == [
        (1, "A 고치기", intent.CHANGED), (2, "B 비교", ""), (1, "A의 로그만 고치기", "")]


def test_the_type_the_user_picked_is_kept_until_the_item_ends(tmp_path):
    rig = make_rig(tmp_path, [
        text_response("네\n" + line(item("A"))),
        text_response("네\n" + line(item("A", "만들기"), relation="이어가기")),
        text_response("네\n" + line(item("새 것", "만들기")))])
    rig.kernel.handle("A")
    row_id = intent_hooks.view(rig.kernel)["items"][0]["id"]
    assert intent_hooks.edit(rig.kernel, {"op": "type", "ids": [row_id], "type": 4}) == {"ok": True}
    rig.kernel.handle("계속")
    assert intent_hooks.view(rig.kernel)["items"][0]["type"] == 4
    assert json.loads(rows(rig, "intent_items")[0]["type_changes"]) == [[7, 4]]
    rig.kernel.handle("새 일")
    assert intent_hooks.view(rig.kernel)["items"][0]["type"] == 6  # 새 일의 항목은 모델 값


@pytest.mark.parametrize("data", [
    {"op": "type", "ids": [999], "type": 4}, {"op": "type", "ids": [1], "type": 99}, {"op": "remove", "ids": []},
    {"op": "merge", "ids": [1]}, {"op": "drop-table"}, {"op": "remove", "ids": "1"},
])
def test_bad_edits_change_nothing(tmp_path, data):
    rig = make_rig(tmp_path, [text_response("네\n" + line(item("A"), item("B")))])
    rig.kernel.handle("A와 B")
    before = rows(rig, "intent_items")
    assert intent_hooks.edit(rig.kernel, data)["ok"] is False
    assert rows(rig, "intent_items") == before


def test_remove_during_work_is_told_to_the_model_at_the_next_call(tmp_path):
    edited: list[int] = []

    def remove_second(_request):
        row_id = intent_hooks.view(rig.kernel)["items"][1]["id"]
        intent_hooks.edit(rig.kernel, {"op": "remove", "ids": [row_id]})
        edited.append(row_id)
        return tool_response(("files_search", {"pattern": "y"}))

    rig = make_rig(tmp_path, [
        tool_response(("intent_set", args(item("A"), item("B"))), ("files_search", {"pattern": "x"})),
        remove_second, text_response("끝")])
    rig.kernel.handle("A와 B")
    second, third = (json.dumps(r.messages, ensure_ascii=False) for r in rig.model.requests[1:])
    assert "항목을 뺐습니다: B" not in second and "항목을 뺐습니다: B" in third
    assert edited and [r.text for r in rig.session.requirements] == ["A"]
    assert len(rig.model.requests) == 3


def test_edit_after_the_work_is_only_recorded(tmp_path):
    rig = make_rig(tmp_path, [text_response("네\n" + line(item("A"), item("B"), item("C"))), text_response("답")])
    rig.kernel.handle("A, B, C")
    ids = [i["id"] for i in intent_hooks.view(rig.kernel)["items"]]
    assert intent_hooks.edit(rig.kernel, {"op": "merge", "ids": ids[:2]})["ok"]
    assert [r["changed"] for r in rows(rig, "intent_items")] == ["", intent.MERGED, ""]
    rig.kernel.handle("다음")
    asked = json.dumps(rig.model.requests[-1].messages, ensure_ascii=False)  # 답 뒤에 바꾼 것은 다음 요청에 "이전 답의 항목"으로 한 번 알린다
    assert "이전 답의 항목" in asked and "합쳤습니다" in asked


# ------------------------------------------------------------------ 5·6. 도구 목록과 앞부분
def test_tools_and_prompt_stay_the_same_until_a_new_conversation(tmp_path):
    rig = make_rig(tmp_path, [text_response("1\n" + line(item("A"))), text_response("2"), text_response("3")])
    rig.kernel.handle("하나")
    rig.kernel._config.raw["intent"]["enabled"] = False
    rig.kernel.handle("둘")
    first, second = rig.model.requests[:2]
    assert first.tools == second.tools and "intent_set" in names(second)
    assert "@@intent" not in rig.sink.responses[-1].text
    rig.kernel.new_conversation()
    rig.kernel.handle("셋")
    third = rig.model.requests[2]
    assert "intent_set" not in names(third) and "이해 기록" not in third.messages[0]["content"]


def test_the_front_of_the_conversation_is_byte_identical_across_turns(tmp_path):
    rig = make_rig(tmp_path, [
        tool_response(("intent_set", args(item("A"), item("B"))), ("files_search", {"pattern": "x"})),
        text_response("끝"), text_response("네")])
    rig.kernel.handle("A와 B 찾아줘")
    intent_hooks.edit(rig.kernel, {"op": "type", "ids": [intent_hooks.view(rig.kernel)["items"][0]["id"]], "type": 2})
    rig.kernel.handle("고마워")

    def front(request, count):
        return json.dumps([request.tools, request.messages[:count]], ensure_ascii=False).encode("utf-8")

    for earlier, later in zip(rig.model.requests, rig.model.requests[1:], strict=False):
        stable = len(earlier.messages) - 1  # 마지막은 호출마다 새로 만드는 꼬리
        assert front(earlier, stable) == front(later, stable)


# ------------------------------------------------------------------ 저장
def test_secrets_are_masked_in_storage(tmp_path):
    secret = "sk-" + "A1b2C3d4" * 6
    rig = make_rig(tmp_path, [text_response("네\n" + "@@intent " + json.dumps(
        args(item(f"키 {secret} 바꾸기", done_when=secret), guesses=[secret])))])
    rig.kernel.handle("키 바꿔줘")
    stored = json.dumps([rows(rig, t) for t in ("intent_items", "intent_records", "intent_configs")])
    assert secret not in stored and rows(rig, "intent_items")


def test_an_old_record_db_opens_and_keeps_its_rows(tmp_path, ohbuba_home):
    ohbuba_home.mkdir(parents=True)
    db = sqlite3.connect(ohbuba_home / "state.db")
    db.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,"
               " started_at REAL NOT NULL, ended_at REAL, status TEXT NOT NULL DEFAULT 'running')")
    db.execute("INSERT INTO runs (session_id, started_at) VALUES ('old', 1)")
    db.commit()
    db.close()
    rig = make_rig(tmp_path, [text_response("네\n" + line(item("A")))])
    rig.kernel.handle("A")
    assert [r["session_id"] for r in rig.observer.rows("runs")][0] == "old" and rows(rig, "intent_items")


def test_a_store_failure_does_not_stop_the_work(tmp_path, monkeypatch):
    def broken(*a, **kw):
        raise sqlite3.OperationalError("disk")

    monkeypatch.setattr(intent.Store, "record", broken)
    rig = make_rig(tmp_path, [text_response("답\n" + line(item("A")))])
    rig.kernel.handle("A")
    assert rig.sink.responses[-1].outcome == "answer" and "@@intent" not in rig.sink.responses[-1].text


# ------------------------------------------------------------------ 웹
def test_the_web_shows_the_items_and_needs_the_csrf_value_to_change_them(tmp_path, ohbuba_home, monkeypatch):
    from test_usability import _stack

    steps = [text_response("네\n" + line(item("가"), item("나"), item("다")))]
    s = _stack(tmp_path, ohbuba_home, steps, monkeypatch, telegram=False)
    try:
        s.web_say("가, 나, 다 해줘")
        view = wait_for(lambda: s.state()["intent"], "이해 기록")
        assert view["show_list"] and [i["goal"] for i in view["items"]] == ["가", "나", "다"]
        first = view["items"][0]["id"]
        resp, _ = s.req("POST", "/api/intent", {"op": "remove", "ids": [first]})
        assert resp.status == 403 and len(s.state()["intent"]["items"]) == 3
        csrf = json.loads(s.req("GET", "/api/connections")[1])["csrf"]
        resp, payload = s.req("POST", "/api/intent", {"op": "remove", "ids": [first], "csrf": csrf})
        assert resp.status == 200 and json.loads(payload) == {"ok": True}
        assert [i["goal"] for i in s.state()["intent"]["items"]] == ["나", "다"]
        assert "@@intent" not in s.req("GET", "/api/state")[1].decode()
    finally:
        s.stop.set()
        s.thread.join(10)


def test_the_screen_never_sees_an_item_before_it_has_its_number(tmp_path, monkeypatch):
    """항목은 저장해 번호를 받은 뒤에 화면에 보인다(번호 0을 읽으면 빼기·합치기가 실패한다)."""
    rig = make_rig(tmp_path, [text_response("네\n" + line(item("가"), item("나")))])
    seen, readers, save = [], [], intent.Store.save_items

    def save_while_the_screen_reads(self, *a):
        reader = threading.Thread(target=lambda: seen.append(intent_hooks.view(rig.kernel)))
        reader.start()
        reader.join(0.3)  # 저장 전에 읽으려 하면 저장이 끝날 때까지 기다려야 한다
        readers.append(reader)
        save(self, *a)

    monkeypatch.setattr(intent.Store, "save_items", save_while_the_screen_reads)
    rig.kernel.handle("가, 나 해줘")
    for reader in readers:
        reader.join(10)
    assert seen and all(i["id"] for view in seen for i in view["items"])


# ------------------------------------------------------------------ 예약과 조건
def test_a_scheduled_run_may_record_and_is_marked_as_scheduled(tmp_path):
    from ohbuba.schedule.unattended import unattended_registry
    from ohbuba.tools.registry import default_registry

    assert "intent_set" in unattended_registry(default_registry(), "off").names
    rig = make_rig(tmp_path, [text_response("결과\n" + line(item("A")))])
    rig.session.kind = "scheduled"
    rig.kernel.handle("A")
    assert rows(rig, "intent_records")[0]["start_kind"] == "예약"
    assert "@@intent" not in rig.sink.responses[-1].text


def test_risk_and_clarity_are_filled_by_code(tmp_path):
    rig = make_rig(tmp_path, [
        tool_response(("intent_set", args(item("지우기", "실행·정리", done_when="없어짐"), guesses=["임시 파일일 것"])),
                      ("shell_run", {"command": "touch made.txt"})),
        text_response("끝")], approver=ScriptedApprover(True))
    rig.kernel.handle("만들어 둬")
    record = rows(rig, "intent_records")[0]
    assert record["risk"] > 0 and record["clarity"] == "추측 있음"
    assert rows(rig, "intent_items")[0]["risk"] == record["risk"]


def test_a_correction_keeps_the_type_the_user_picked(tmp_path):
    rig = make_rig(tmp_path, [
        text_response("네\n" + line(item("A 고치기"))),
        text_response("네\n" + line(item("A의 로그만 고치기", "만들기", fix_item=1), relation="정정"))])
    rig.kernel.handle("A 고쳐")
    intent_hooks.edit(rig.kernel, {"op": "type", "ids": [intent_hooks.view(rig.kernel)["items"][0]["id"]], "type": 4})
    rig.kernel.handle("아니, 로그만")
    assert [(i["goal"], i["type"]) for i in intent_hooks.view(rig.kernel)["items"]] == [("A의 로그만 고치기", 4)]


def test_the_model_cannot_bring_back_a_removed_item(tmp_path):
    rig = make_rig(tmp_path, [
        text_response("네\n" + line(item("A"), item("B"))),
        text_response("네\n" + line(item("A"), item("B"), relation="이어가기"))])
    rig.kernel.handle("A와 B")
    intent_hooks.edit(rig.kernel, {"op": "remove", "ids": [intent_hooks.view(rig.kernel)["items"][1]["id"]]})
    rig.kernel.handle("계속")
    assert [i["goal"] for i in intent_hooks.view(rig.kernel)["items"]] == ["A"]


# ------------------------------------------------------------------ 작업 중에 온 말(B)
def midrun_rig(tmp_path, steps):
    gw, web, _ = _make_gw()
    model = HookModel([step(gw) if getattr(step, "takes_gateway", False) else step for step in steps])
    rig = _rig_with_gw(tmp_path, model, gw)
    rig.kernel._gate._shell = "posix"
    return gw, web, rig


def says(text: str, response):
    """모델 호출 중에 사용자의 말이 온 것처럼 만든다."""
    def make(gw):
        def step(_req):
            assert gw.submit(_user_event(gw, "web", text)) == "midrun"
            return response
        return step
    make.takes_gateway = True
    return make


def record_call(*items, relation="새 일"):
    return ("intent_set", args(*items, relation=relation))


def write(name: str):
    return ("files_edit", {"path": name, "start_line": 1, "end_line": 0, "old_text": "", "new_text": name})


def links(rig):
    by_id = {r["id"]: r["goal"] for r in rows(rig, "intent_items")}
    return [(r["seq"], by_id.get(r["item_id"])) for r in rows(rig, "intent_messages")]


def live_goals(rig):
    return [i.goal for i in intent_hooks.items(rig.kernel).active()]


@pytest.mark.intent_reminder
@pytest.mark.parametrize("relation", ["이어가기", "새 일"])  # 새 일로 잘못 적어도 남은 항목은 지우지 않는다
def test_an_added_request_becomes_an_item_linked_to_its_number(tmp_path, relation):
    _gw, _web, rig = midrun_rig(tmp_path, [
        says("b도 만들어 줘", tool_response(record_call(item("a 만들기")), write("a.txt"))),
        tool_response(record_call(item("b 만들기"), relation=relation), write("a.txt"), write("b.txt")),
        text_response("끝")])
    _run_turn_via_gw(_gw, rig, "a 만들어 줘")
    assert live_goals(rig) == ["a 만들기", "b 만들기"]
    assert links(rig) == [(1, "b 만들기")]
    assert not rig.observer.rows("events", kind="intent_midrun_reminder")


@pytest.mark.intent_reminder
def test_a_correction_changes_the_item_and_is_linked(tmp_path):
    gw, _web, rig = midrun_rig(tmp_path, [
        says("a 말고 b", tool_response(record_call(item("a 만들기")), write("a.txt"))),
        tool_response(record_call(item("b 만들기", fix_item=1), relation="정정"), write("b.txt")),
        text_response("끝")])
    _run_turn_via_gw(gw, rig, "a 만들어 줘")
    assert live_goals(rig) == ["b 만들기"] and links(rig) == [(1, "b 만들기")]
    assert [r["changed"] for r in rows(rig, "intent_items")] == ["바뀜", ""]


@pytest.mark.intent_reminder
def test_without_a_new_record_the_next_write_is_returned_once(tmp_path):
    seen = {}

    def resend(req):
        seen["tools"] = [str(m["content"]) for m in req.messages if m["role"] == "tool"]
        return tool_response(write("b.txt"))

    gw, _web, rig = midrun_rig(tmp_path, [
        says("b로 해 줘", tool_response(record_call(item("만들기")), write("a.txt"))),
        tool_response(write("b.txt")), resend, text_response("끝")])
    _run_turn_via_gw(gw, rig, "만들어 줘")
    assert seen["tools"][-1] == intent_hooks.MIDRUN_REMINDER_TEXT
    assert (rig.session.workspace.primary / "b.txt").exists()
    assert len(rig.observer.rows("events", kind="intent_midrun_reminder")) == 1
    assert not rig.observer.rows("events", kind="intent_reminder")
    assert links(rig) == [(1, None)]  # 기록이 따라오지 않아도 번호는 남는다
    assert any(intent_hooks.MIDRUN_HINT in str(m["content"]) for m in rig.session.conversation if m["role"] == "user")


@pytest.mark.intent_reminder
def test_without_any_record_a_midrun_message_returns_the_write_only_once(tmp_path):
    gw, _web, rig = midrun_rig(tmp_path, [
        says("b로", tool_response(write("a.txt"))),
        tool_response(write("b.txt")), tool_response(write("b.txt")), text_response("끝")])
    _run_turn_via_gw(gw, rig, "만들어 줘")
    assert (rig.session.workspace.primary / "b.txt").exists()
    assert len(rig.observer.rows("events", kind="intent_midrun_reminder")) == 1
    assert not rig.observer.rows("events", kind="intent_reminder")


def test_a_line_in_the_final_answer_links_the_message(tmp_path):
    gw, web, rig = midrun_rig(tmp_path, [
        says("b도 알려 줘", tool_response(record_call(item("a 찾기", "조사·비교")))),
        text_response("둘 다 답합니다.\n" + line(item("b 찾기", "조사·비교"), relation="이어가기"))])
    _run_turn_via_gw(gw, rig, "a 알려 줘")
    assert live_goals(rig) == ["a 찾기", "b 찾기"] and links(rig) == [(1, "b 찾기")]
    assert "@@intent" not in "".join(web.texts())


def test_the_line_of_an_unsent_answer_is_kept_and_not_linked_to_the_new_message(tmp_path):
    gw, _web, rig = midrun_rig(tmp_path, [
        says("b도", text_response("a입니다.\n" + line(item("a 답", "바로 답")))),
        text_response("b입니다.")])
    _run_turn_via_gw(gw, rig, "a?")
    assert live_goals(rig) == ["a 답"] and links(rig) == [(1, None)]


def test_off_adds_no_hint_and_links_nothing(tmp_path):
    gw, _web, rig = midrun_rig(tmp_path, [
        says("b로", tool_response(write("a.txt"))), text_response("끝")])
    rig.kernel._active_context().intent_on = False  # 끈 채로 시작한 대화
    _run_turn_via_gw(gw, rig, "만들어 줘")
    assert not any(intent_hooks.MIDRUN_HINT in str(m["content"]) for m in rig.session.conversation)
    assert not rows(rig, "intent_messages")


@pytest.mark.intent_reminder
def test_after_a_new_record_later_writes_are_not_returned(tmp_path):
    gw, _web, rig = midrun_rig(tmp_path, [
        says("b도", tool_response(record_call(item("a 만들기")), write("a.txt"))),
        tool_response(record_call(item("b 만들기"), relation="이어가기")),
        tool_response(write("b.txt")), text_response("끝")])
    _run_turn_via_gw(gw, rig, "a 만들어 줘")
    assert (rig.session.workspace.primary / "b.txt").exists()
    assert not rig.observer.rows("events", kind="intent_midrun_reminder")


def _change_type_during_work(tmp_path, *, methods: bool, during: bool = True):
    config = Config()
    config.raw["methods"]["enabled"] = methods
    rig = None

    def change(_request):
        row_id = intent_hooks.view(rig.kernel)["items"][0]["id"]
        assert intent_hooks.edit(rig.kernel, {"op": "type", "ids": [row_id], "type": 4}) == {"ok": True}
        return tool_response(("files_read", {"path": "a.txt"}))

    first = tool_response(("intent_set", {"relation": "새 일", "items": [{"goal": "로그 오류", "type": "고치기"}]}))
    steps = [first, change, text_response("끝")] if during else [first, text_response("끝"), text_response("둘")]
    rig = make_rig(tmp_path, steps, config=config)
    (rig.workspace_root / "a.txt").write_text("x\n", encoding="utf-8")
    rig.kernel.handle("로그 오류 고쳐 줘")
    if not during:
        row_id = intent_hooks.view(rig.kernel)["items"][0]["id"]
        intent_hooks.edit(rig.kernel, {"op": "type", "ids": [row_id], "type": 4})
        rig.kernel.handle("계속")
    return rig


def _type_notices(request):
    return [m["content"] for m in request.messages if "유형을 바꿨습니다" in str(m.get("content"))]


@pytest.mark.parametrize("methods", [True, False])
def test_type_change_during_work_is_told_once_without_touching_the_front(tmp_path, methods):
    rig = _change_type_during_work(tmp_path, methods=methods)
    before, after = rig.model.requests[1], rig.model.requests[2]
    (note,) = _type_notices(after)
    assert not _type_notices(before) and "로그 오류" in note and "원인 찾기" in note
    assert ("방법표" in note) is methods
    assert after.messages[0] == before.messages[0] and after.tools == before.tools


@pytest.mark.parametrize("methods", [True, False])
def test_type_change_after_the_answer_is_told_once_as_the_previous_answers_item(tmp_path, methods):
    rig = _change_type_during_work(tmp_path, methods=methods, during=False)
    assert not any(_type_notices(r) for r in rig.model.requests[:2])  # 바꾸기 전 호출에는 없다
    (note,) = _type_notices(rig.model.requests[2])  # 다음 요청의 첫 모델 호출
    assert "이전 답의 항목" in note and "로그 오류" in note and "원인 찾기" in note
    assert "이제부터" not in note and "따르세요" not in note  # 새 주제의 요청까지 그 방법을 따르라고 읽히면 안 된다


def _after_answer_rig(tmp_path, *, then):
    """답이 끝난 뒤(실행 중이 아님) 항목을 둘 만들어 두고, then(rig)로 바꾼 다음 요청을 보낸다."""
    steps = [text_response("네\n" + line(item("A"), item("B"))), tool_response(("files_search", {"pattern": "x"})),
             text_response("끝"), text_response("셋")]
    rig = make_rig(tmp_path, steps)
    rig.kernel.handle("A와 B")
    assert rig.kernel._run is None
    then(rig)
    return rig


@pytest.mark.parametrize("edit", [
    {"op": "type", "pick": 0, "type": 4, "word": "유형을 바꿨"}, {"op": "remove", "pick": 1, "word": "뺐습니다"},
    {"op": "merge", "pick": None, "word": "합쳤습니다"}])
def test_every_edit_after_the_answer_reaches_the_next_request_once(tmp_path, edit):
    def change(rig):
        ids = [i["id"] for i in intent_hooks.view(rig.kernel)["items"]]
        data = {"op": edit["op"], "ids": ids if edit["pick"] is None else [ids[edit["pick"]]]}
        if "type" in edit:
            data["type"] = edit["type"]
        assert intent_hooks.edit(rig.kernel, data) == {"ok": True}

    rig = _after_answer_rig(tmp_path, then=change)
    rig.kernel.handle("이어서 해 줘")  # 모델 호출이 둘(도구 한 번)인 요청
    first, second = rig.model.requests[1], rig.model.requests[2]
    notes = [m["content"] for m in first.messages if edit["word"] in str(m.get("content"))]
    assert len(notes) == 1 and "이전 답의 항목" in notes[0]
    assert "이제부터 방법표" not in notes[0]
    assert not any(edit["word"] in str(m.get("content")) and "이전 답의 항목" in str(m.get("content")) for m in rig.model.requests[0].messages)
    # 같은 요청의 다음 호출에는 대화에 이미 있는 그 한 줄뿐이다(새로 또 붙지 않는다)
    assert sum(edit["word"] in str(m.get("content")) for m in second.messages) == 1
    rig.kernel.handle("그리고 또")
    assert sum(edit["word"] in str(m.get("content")) for m in rig.model.requests[-1].messages) == 1  # 세 번째 요청에서 두 번째로 붙지 않는다


def test_an_edit_after_the_answer_does_not_cross_into_a_new_conversation(tmp_path):
    def change(rig):
        row_id = intent_hooks.view(rig.kernel)["items"][0]["id"]
        assert intent_hooks.edit(rig.kernel, {"op": "remove", "ids": [row_id]})["ok"]

    rig = _after_answer_rig(tmp_path, then=change)
    rig.kernel.new_conversation()
    rig.kernel.handle("전혀 다른 일")
    assert not any("이전 답의 항목" in str(m.get("content")) for r in rig.model.requests[1:] for m in r.messages)
