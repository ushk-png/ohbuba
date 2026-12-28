"""설정 화면에서 저장한 verify.·intent.·prohibit.·schedule.이 재시작 없이 적용되는지(켜기와 끄기). 모델은 가짜다."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from fakes import make_rig
from ohbuba.config import Config, ohbuba_home
from ohbuba.config_apply import apply_live
from ohbuba.gateway.web.run import live_appliers
from ohbuba.models.fake import FakeModel, text_response, tool_response
from ohbuba.observe import Observer
from ohbuba.schedule.commands import _SERVICE, clear_service
from ohbuba.schedule.runner import ScheduleSwitch, build_schedule_loop
from ohbuba.schedule.store import Schedule, ScheduleStore


def save(rig, key, value, switch=None):
    """설정 저장 뒤의 반영. 재시작이 필요하다고 나오지 않아야 한다."""
    result = apply_live({key: value}, live_appliers(None, rig.kernel, switch))
    assert result["applied_keys"] == [key] and not result["restart"], result


def intent_call():
    return tool_response(("intent_set", {"relation": "새 일", "items": [{"goal": "인사 고치기", "type": "고치기"}]}))


def edit(old, new):
    return tool_response(("files_edit", {"path": "a.py", "start_line": 1, "end_line": 1, "old_text": old, "new_text": new}))


def rig_with_file(tmp_path, steps):
    rig = make_rig(tmp_path, steps)
    (rig.workspace_root / "a.py").write_text("x = 1\n", encoding="utf-8")
    return rig


def verify_rows(rig):
    db = rig.kernel._observer.db
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'verify_results'").fetchone():
        return 0
    return db.execute("SELECT COUNT(*) FROM verify_results").fetchone()[0]


def test_verify_off_then_on_in_the_same_conversation(tmp_path):
    steps = []
    for old, new in (("x = 1", "x = 2"), ("x = 2", "x = 3")):
        steps += [intent_call(), edit(old, new), text_response("끝"), text_response("끝")]
    rig = rig_with_file(tmp_path, steps)
    save(rig, "verify.enabled", False)
    rig.kernel.handle("x를 2로 고쳐 줘")
    assert verify_rows(rig) == 0
    del rig.model._steps[: len(rig.model._steps) - 4]  # 앞 요청이 쓰지 않은 응답은 버린다
    save(rig, "verify.enabled", True)
    rig.kernel.handle("x를 3으로 고쳐 줘")
    assert verify_rows(rig) > 0


def tool_names(request):
    return {t["function"]["name"] for t in request.tools}


@pytest.mark.parametrize("start", [True, False])
def test_intent_applies_from_the_next_conversation(tmp_path, start):
    config = Config()
    config.raw["intent"]["enabled"] = start
    rig = make_rig(tmp_path, [text_response("하나"), text_response("둘"), text_response("셋")], config=config)
    rig.kernel.handle("안녕")
    save(rig, "intent.enabled", not start)
    rig.kernel.handle("또 안녕")
    first, same = rig.model.requests
    assert same.messages[0] == first.messages[0] and same.tools == first.tools  # 지금 대화의 앞부분은 그대로
    rig.kernel.new_conversation()
    rig.kernel.handle("새 대화")
    assert ("intent_set" in tool_names(rig.model.requests[2])) is (not start)


def test_prohibit_off_then_on(tmp_path):
    rig = rig_with_file(tmp_path, [text_response("네"), edit("x = 1", "x = 2"), text_response("끝")])
    save(rig, "prohibit.enabled", False)
    rig.kernel.handle("a.py는 건드리지 마.")
    rig.kernel.handle("값을 2로 바꿔 줘")
    assert (rig.workspace_root / "a.py").read_text(encoding="utf-8") == "x = 2\n"

    other = tmp_path / "on"
    other.mkdir()
    rig = rig_with_file(other, [text_response("네"), edit("x = 1", "x = 2"), text_response("끝")])
    save(rig, "prohibit.enabled", False)
    save(rig, "prohibit.enabled", True)
    rig.kernel.handle("a.py는 건드리지 마.")
    rig.kernel.handle("값을 2로 바꿔 줘")
    assert (rig.workspace_root / "a.py").read_text(encoding="utf-8") == "x = 1\n"


# ------------------------------------------------------------------ 예약
def switch_for(rig, clock, model):
    observer = Observer(ohbuba_home() / "state.db", clock)
    return ScheduleSwitch(rig.kernel.config, lambda: build_schedule_loop(
        rig.kernel.config, model, observer, None, clock=clock))


def add_schedule(rig):
    store = ScheduleStore(ohbuba_home(), rig.kernel.config.raw)
    store.save(Schedule(id="s1", name="점검", schedule={"daily": "09:00"}, workdir=str(rig.workspace_root),
                        prompt="상태를 정리해 줘.", created_by="user_command"))
    return store


def test_schedule_on_off_on(tmp_path, clock):
    clock.t = datetime(2026, 12, 16, 15, 0, tzinfo=ZoneInfo("Asia/Seoul")).timestamp()
    clear_service()
    rig = make_rig(tmp_path, [])
    switch = switch_for(rig, clock, FakeModel([text_response("끝")]))
    assert switch.apply() and switch.loop is None and switch.step() is None  # 꺼진 채 시작

    save(rig, "schedule.enabled", True, switch)
    store = add_schedule(rig)
    assert switch.active and _SERVICE.get("loop") is switch.loop
    assert switch.loop.scheduler.run_now("s1")[0]
    assert switch.step()["status"] == "completed"

    clock.t += 60
    assert switch.loop.scheduler.run_now("s1")[0]
    save(rig, "schedule.enabled", False, switch)
    assert not switch.active and "loop" not in _SERVICE and switch.step() is None
    assert sorted(r["status"] for r in store.runs("s1")) == ["completed", "missed"]  # 기다리던 것은 하지 않는다

    save(rig, "schedule.enabled", True, switch)
    assert switch.active and _SERVICE.get("loop") is switch.loop
    clear_service()


def test_schedule_other_keys_are_reread(tmp_path, clock):
    rig = make_rig(tmp_path, [])
    rig.kernel.config.raw["schedule"]["enabled"] = True
    switch = switch_for(rig, clock, FakeModel([]))
    assert switch.apply()
    save(rig, "schedule.max_queue", 2, switch)
    save(rig, "schedule.total_daily_usd", 1.5, switch)
    save(rig, "schedule.digest_time", "07:30", switch)
    assert switch.loop.scheduler.max_queue == 2 and switch.loop.scheduler.budget.total_daily == 1.5
    assert switch.loop.notifier.digest_at.hour == 7
    clear_service()


def test_schedule_without_a_model_says_restart(tmp_path, clock):
    rig = make_rig(tmp_path, [])
    switch = switch_for(rig, clock, None)
    result = apply_live({"schedule.enabled": True}, live_appliers(None, rig.kernel, switch))
    assert result["restart"] and result["pending_keys"] == ["schedule.enabled"]
