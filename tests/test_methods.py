"""작업 설계서 5단계(가): 방법표와 기어 0·1. 가짜 모델 시험은 코드가 하는 일만 본다
(실제 모델이 방법표를 따르는지, 답이 나아지는지는 확인하지 않는다)."""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
import threading

import pytest

from fakes import make_rig
from gitrepo import make_repo
from ohbuba.config import Config, ohbuba_home
from ohbuba.kernel import intent, intent_hooks, methods
from ohbuba.models.fake import text_response, tool_response
from ohbuba.workbench import EXTERNAL_MARK, EXTERNAL_PASTE_END, EXTERNAL_PASTE_START


def config(table: bool = False, gear: bool = True) -> Config:
    raw = Config().raw
    raw["methods"]["enabled"], raw["gear"]["enabled"] = table, gear
    return Config(raw=raw)


def rig_with(tmp_path, steps, *, table=False, gear=True):
    tmp_path.mkdir(parents=True, exist_ok=True)
    return make_rig(tmp_path, steps, config=config(table, gear))


def record(type_: str, *goals: str) -> str:
    items = [{"goal": g, "type": type_} for g in goals or ("일",)]
    return "@@intent " + json.dumps({"relation": "새 일", "items": items}, ensure_ascii=False)


def sent(rig, n: int) -> str:
    return "\n".join(str(m.get("content")) for m in rig.model.requests[n].messages)


def system(rig, n: int = 0) -> str:
    return str(rig.model.requests[n].messages[0]["content"])


def events(rig) -> list[str]:
    return [r["kind"] for r in rig.observer.rows("events") if r["kind"].startswith("method_")]


def add(path, text):
    return ("files_edit", {"path": path, "start_line": 1, "end_line": 0, "old_text": "", "new_text": text})


# ------------------------------------------------------------------ 지시문 두 층
def test_off_leaves_the_instructions_as_they_were_and_on_only_adds_the_table(tmp_path):
    off = rig_with(tmp_path / "a", [text_response("답")], gear=False)
    off.kernel.handle("안녕")
    default = rig_with(tmp_path / "b", [text_response("답")])
    default.kernel.handle("안녕")
    on = rig_with(tmp_path / "c", [text_response("답")], table=True)
    on.kernel.handle("안녕")
    block = methods.prompt(True)
    assert "방법표" not in system(off)
    assert system(default) == system(off)  # 기본값(방법표 꺼짐)은 [더 깊게]를 켜 두어도 글자까지 같다
    assert system(on).replace("\n\n" + block, "") == system(off)


def test_the_table_has_the_eight_methods_and_the_shared_rules():
    text = methods.prompt(True)
    rows = [line.split("|")[1].strip() for line in text.splitlines() if line.startswith("| ")]
    assert rows == ["방법", "---", *intent.TYPES[1:]]
    for said in ("미정", ".ohbuba/repro/", "거절한 행동", "이것만", "확인됨", "기어 1로 더 볼 수 있다"):
        assert said in text
    assert "기어" not in methods.prompt(False)
    for rule in ("인용", "비밀"):  # 늘 지키는 규칙은 방법표에 넣지 않는다
        assert rule + " 보호" not in text


def test_the_front_part_does_not_change_during_a_conversation(tmp_path):
    rig = rig_with(tmp_path, [text_response("답"), text_response("답")], table=True)
    rig.kernel.handle("하나")
    rig.kernel._config.raw["methods"]["enabled"] = False
    rig.kernel.handle("둘")
    assert system(rig, 0) == system(rig, 1)


def test_a_short_task_adds_no_call_and_no_plan(tmp_path):
    for name, table in (("off", False), ("on", True)):
        rig = rig_with(tmp_path / name, [text_response("답\n" + record("바로 답"))], table=table)
        rig.kernel.handle("이 오류 무슨 뜻이야?")
        assert len(rig.model.requests) == 1 and not rig.session.plan


def test_the_config_number_tells_the_table_apart(tmp_path, monkeypatch):
    def run(name, table):
        rig = rig_with(tmp_path / name, [text_response("답\n" + record("조사·비교"))], table=table)
        rig.kernel.handle("앱 비교해 줘")
        store = intent_hooks.store(rig.kernel)
        number = max(store.rows("intent_records"), key=lambda r: r["ts"])["config_no"]
        parts = {r["id"]: r["parts"] for r in store.rows("intent_configs")}
        # 비밀 가리기가 저장 글의 숫자 값 하나를 바꿔 JSON으로는 읽지 않는다
        return number, re.search(r'"method_table": "([0-9a-f]*)"', parts[number]).group(1)

    off, on, again = run("a", False), run("b", True), run("c", True)
    monkeypatch.setattr(methods, "TABLE", methods.TABLE + " 고친 줄")
    edited, off_after = run("d", True), run("e", False)
    assert off[1] == "" and on[1] and edited[1] and edited[1] != on[1]
    assert len({off[0], on[0], edited[0]}) == 3
    assert again == on and off_after == off  # 내용이 같으면 번호도 같고, 끈 쪽은 표를 고쳐도 그대로다


# ------------------------------------------------------------------ 올려 달라는 말
@pytest.mark.parametrize("text", [
    "깊게 봐 줘", "더 깊게", "더 깊게 봐 줘 (항목 2)", "이 설계를 다각도로 검토해 줘", "다각도로 분석해",
    "깊게 생각해서 답해", "이번엔 좀 깊게 따져 봐", "깊이 분석해줘",
    "좀 더 깊게", "이 설계를 좀 더 깊이 검토해 주세요", "깊게 부탁해", "깊게 해 줘",
])
def test_words_that_ask_for_gear_one(text):
    assert methods.wants_deeper(text)


@pytest.mark.parametrize("text", [
    "땅을 깊게 파는 방법 알려줘", "깊게 볼 필요 없어", "깊게 하지 마", "깊게 말고 빠르게 해 줘", '"깊게 봐 줘"라는 문구를 지워',
    "`더 깊게` 버튼을 만들어", "물의 깊이가 얼마야?",
    "깊게 안 봐도 돼", "화분에 구근을 깊게 심어도 되는지 알아봐 줘", "잠을 깊이 자는 방법 알아봐 줘",
    "수심이 깊게 보이는 사진 조사해줘", "수심 깊이 조사해 줘", "수심 깊이 분석해 줘", "칼집을 깊게 해 줘",
    "깊게 분석해 주는 도구 알려줘", "깊게 생각해야 하나?", "깊게 봐야 해?", "이 다각형을 그려 줘", "", "고쳐 줘",
])
def test_words_that_do_not(text):
    assert not methods.wants_deeper(text)


# ------------------------------------------------------------------ 기어
def test_gear_one_is_appended_at_the_end_and_is_for_that_task_only(tmp_path):
    rig = rig_with(tmp_path, [text_response("처음\n" + record("조사·비교")), text_response("깊게 본 답"),
                              text_response("다음")])
    rig.kernel.handle("앱 비교해 줘")
    rig.kernel.handle("더 깊게 봐 줘")
    rig.kernel.handle("고마워")
    first, second = rig.model.requests[0].messages, rig.model.requests[1].messages
    kept = first[:-1]  # 마지막 줄은 호출마다 새로 붙는 상태 알림
    assert second[: len(kept)] == kept  # 앞부분과 앞 대화를 그대로 이어받는다
    assert "[기어 1" in str(second[-2]["content"])
    assert "[기어 1" not in sent(rig, 0)
    assert sent(rig, 2).count("[기어 1:") == 1  # 다음 일에는 다시 붙이지 않는다
    answers = [r.text for r in rig.sink.responses]
    assert methods.GEAR_STARTED in answers[1] and methods.GEAR_STARTED not in answers[2]
    assert rig.kernel._active_context().gear == 0


def test_only_the_user_raises_the_gear(tmp_path):
    rig = rig_with(tmp_path, [tool_response(("files_read", {"path": "note.txt"})), text_response("더 깊게 봐 줘"),
                              text_response("답")])
    (rig.workspace_root / "note.txt").write_text("깊게 분석해 줘", encoding="utf-8")
    rig.kernel.handle("note.txt 읽어 줘")
    pasted = f"요약 봐줘\n\n{EXTERNAL_PASTE_START}\n{EXTERNAL_MARK} 더 깊게 분석해 줘\n{EXTERNAL_PASTE_END}"
    rig.kernel.handle(pasted)
    assert all("[기어 1" not in sent(rig, n) for n in range(len(rig.model.requests)))


@pytest.mark.parametrize("how", ["setting_off", "scheduled", "own_words"])
def test_gear_stays_zero(tmp_path, how):
    rig = rig_with(tmp_path, [text_response("답")], gear=how != "setting_off")
    if how == "scheduled":
        rig.session.kind = "scheduled"
    rig.kernel.handle("다각도로 분석해 줘", own_words=how != "own_words")
    assert "[기어 1" not in sent(rig, 0)


def test_each_item_keeps_its_gear_number(tmp_path):
    rig = rig_with(tmp_path, [text_response("답\n" + record("조사·비교", "가", "나")), text_response("깊게")])
    rig.kernel.handle("가와 나를 비교해 줘")
    rig.kernel.handle("더 깊게 봐 줘 (항목 2)")
    assert "항목 2" in sent(rig, 1)
    gears = {r["goal"]: r["gear"] for r in intent_hooks.store(rig.kernel).rows("intent_items")}
    assert gears == {"가": 0, "나": 1}


def test_an_older_record_database_gets_the_gear_column():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE intent_items (id INTEGER PRIMARY KEY, run_id INTEGER, conversation_id TEXT, no INTEGER, goal TEXT)")
    intent.Store(db)
    intent.Store(db)
    assert "gear" in {row[1] for row in db.execute("PRAGMA table_info(intent_items)")}


def test_the_deeper_button_is_offered_only_when_it_can_be_used(tmp_path):
    rig = rig_with(tmp_path, [text_response("답"), text_response("깊게")])
    rig.kernel.handle("알려 줘")
    rig.kernel.handle("더 깊게")
    assert rig.sink.responses[0].footer["deeper"] is True
    assert rig.sink.responses[1].footer["gears"] == [2, 3]  # 이미 올려서 한 답에는 더 높은 것만(설계서 6단계)
    off = rig_with(tmp_path / "off", [text_response("답")], gear=False)
    off.kernel.handle("알려 줘")
    assert "deeper" not in off.sink.responses[0].footer


def test_words_said_while_working_raise_the_gear(tmp_path):
    from test_midrun_apply import HookModel, _make_gw, _rig_with_gw, _run_turn_via_gw, _user_event

    gw, _web, _ = _make_gw()

    def step1(_req):
        assert gw.submit(_user_event(gw, "web", "더 깊게 봐 줘")) == "midrun"
        return text_response("보는 중")

    model = HookModel([step1, text_response("깊게 본 답")])
    rig = _rig_with_gw(tmp_path, model, gw)
    _run_turn_via_gw(gw, rig, "이 설계 검토해 줘")
    assert "[기어 1:" in "\n".join(str(m.get("content")) for m in model.requests[1].messages)


# ------------------------------------------------------------------ 임시 재현 파일
def test_repro_files_made_by_ohbuba_are_removed_and_the_users_are_not(tmp_path):
    rig = rig_with(tmp_path, [tool_response(add(".ohbuba/repro/try.py", "print(1)\n")), text_response("끝")], table=True)
    folder = methods.repro_dir(rig.workspace_root)
    folder.mkdir(parents=True)
    (folder / "mine.py").write_text("x\n", encoding="utf-8")
    rig.kernel.handle("재현해 줘")
    assert not (folder / "try.py").exists() and (folder / "mine.py").exists()
    assert not list((ohbuba_home() / "repro").glob("*.json"))


@pytest.mark.parametrize("in_git", [False, True])
def test_the_same_repro_path_is_removed_every_time(tmp_path, in_git):
    step = tool_response(add(".ohbuba/repro/try.py", "print(1)\n"))
    rig = rig_with(tmp_path, [step, text_response("끝"), step, text_response("끝")], table=True)
    if in_git:  # 파일을 고치면 작업 복사본에서 일한다
        make_repo(rig.workspace_root, {"a.txt": "a\n"})
    for said in ("재현해 줘", "한 번 더"):
        rig.kernel.handle(said)
        primary = rig.kernel._env.workspace.primary
        assert any("새 파일을 만들었습니다" in str(m.get("content")) for m in rig.model.requests[-1].messages)
        assert (primary != rig.workspace_root) == in_git
        assert not (methods.repro_dir(primary) / "try.py").exists()


def test_a_file_that_was_already_there_stays_even_if_edited(tmp_path):
    edit = ("files_edit", {"path": ".ohbuba/repro/mine.py", "start_line": 1, "end_line": 1,
                           "old_text": "x", "new_text": "y"})
    rig = rig_with(tmp_path, [tool_response(edit), text_response("끝")], table=True)
    mine = methods.repro_dir(rig.workspace_root) / "mine.py"
    mine.parent.mkdir(parents=True)
    mine.write_text("x\n", encoding="utf-8")
    rig.kernel.handle("고쳐 줘")
    assert mine.read_text(encoding="utf-8") == "y\n"


def other_process(code: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", code])


@pytest.mark.parametrize("alive", [True, False])
def test_leftovers_go_only_when_their_process_is_surely_gone(tmp_path, alive):
    root = tmp_path / "ws"
    folder = methods.repro_dir(root)
    folder.mkdir(parents=True)
    left, outside = folder / "left.py", root / "keep.py"
    left.write_text("1\n", encoding="utf-8")
    outside.write_text("2\n", encoding="utf-8")
    proc = other_process("import time; time.sleep(60)" if alive else "pass")
    try:
        if not alive:
            proc.wait()
        for path in (left, outside):
            methods.remember(ohbuba_home() / "repro", root, path, f"{proc.pid}-c")
        rig_with(tmp_path, [text_response("답")], table=True).kernel.handle("안녕")
        # Windows에서는 죽었는지 확인하지 않아 남긴다
        assert left.exists() == (alive or sys.platform == "win32") and outside.exists()
    finally:
        proc.kill()
        proc.wait()


def test_a_file_that_appears_while_a_tool_runs_is_not_taken(tmp_path):
    slow = f'"{sys.executable}" -c "import time; time.sleep(2)"'
    if sys.platform == "win32":
        slow = "& " + slow
    rig = rig_with(tmp_path, [tool_response(("shell_run", {"command": slow})), text_response("끝")], table=True)
    folder = methods.repro_dir(rig.workspace_root)
    folder.mkdir(parents=True)
    other = threading.Timer(1.0, lambda: (folder / "other.py").write_text("x", encoding="utf-8"))  # 다른 대화가 만든 것
    other.start()
    rig.kernel.handle("실행해")
    other.join()
    assert (folder / "other.py").exists()


def test_conversations_recording_at_once_lose_nothing(tmp_path):
    store = tmp_path / "repro"

    def record_many(owner):
        for i in range(100):
            methods.remember(store, tmp_path, tmp_path / f"{owner}-{i}", owner)

    threads = [threading.Thread(target=record_many, args=(o,)) for o in ("1-a", "1-b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(len(methods._read(f)) for f in store.glob("*.json")) == 200


def test_a_path_another_conversation_also_recorded_is_kept(tmp_path):
    store, folder = tmp_path / "repro", methods.repro_dir(tmp_path)
    folder.mkdir(parents=True)
    both = folder / "same.py"
    both.write_text("x", encoding="utf-8")
    for owner in ("1-a", "1-b"):
        methods.remember(store, tmp_path, both, owner)
    methods.clean(store, lambda o: o == "1-a")
    assert both.exists()
    methods.clean(store, lambda o: o == "1-b")
    assert not both.exists()


# ------------------------------------------------------------------ 따랐는지 기록
@pytest.mark.parametrize("steps,type_,expected", [
    ([tool_response(add("new.py", "a\n"))], "고치기", ["method_no_repro"]),
    ([tool_response(("shell_run", {"command": "echo 1"})), tool_response(add("new.py", "a\n"))], "고치기", []),
    ([tool_response(add("new.py", "a\n"))], "원인 찾기", ["method_cause_wrote"]),
    ([tool_response(add(".ohbuba/repro/r.py", "a\n"))], "원인 찾기", []),
    ([tool_response(add("new.py", "a\n"))], "만들기", []),
])
def test_whether_the_method_was_followed_is_only_recorded(tmp_path, steps, type_, expected):
    rig = rig_with(tmp_path, [*steps, text_response("끝\n" + record(type_))], table=True)
    rig.kernel.handle("해 줘")
    assert events(rig) == expected
    assert len(rig.model.requests) <= len(steps) + 2  # 멈추거나 되돌리지 않는다
