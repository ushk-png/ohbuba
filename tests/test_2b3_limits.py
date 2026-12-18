"""2B-3: 상한과 자동 정지(가짜 모델, 가짜 HTTP 서버, 가짜 시계, 임시 HOME, 가짜 PATH, 실제 모델 호출 없음).

통과 기준(설계 2-B 구현 단계 2B-3):
- 가짜 서버로 402가 나면 모든 예약이 멈추고 알림은 한 번뿐
- 한도 초과 시 안전한 지점에서 중단(1회 비용·단계 수, 예약별·전체 비용)
- 실패 비용이 합산됨
- 연속 3회 실패 시 자동으로 꺼짐
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from fakes import make_rig
from ohbuba import config_schema
from ohbuba.commands import handle_command
from ohbuba.config import DEFAULTS, Config, ohbuba_home
from ohbuba.errors import ConfigError
from ohbuba.models.fake import FakeModel, text_response, tool_response
from ohbuba.models.recovery import SERVER, ProviderError
from ohbuba.models.xai import XaiModel
from ohbuba.observe import Observer
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.schedule import limits as schedule_limits
from ohbuba.schedule.limits import (
    Budget,
    consecutive_failures,
    consecutive_limit_stops,
    worst_month_usd,
)
from ohbuba.schedule.runner import UnattendedRunner
from ohbuba.schedule.scheduler import Scheduler, run_id
from ohbuba.schedule.store import Schedule, ScheduleStore
from ohbuba.tools.base import ToolRegistry, ToolResult
from ohbuba.tools.registry import default_registry

SEOUL = ZoneInfo("Asia/Seoul")
PROMPT = "상태를 읽고 정리해줘."


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("PATH", str(fake_bin))
    # 하루·달 경계는 컴퓨터 시간대 자정이다(점검 B C10). 이 시험들은 서울에 있는 컴퓨터를 가정한다
    monkeypatch.setattr(schedule_limits, "computer_zone", lambda now: SEOUL)


class Reader:
    name = "fake_read"
    action_class = ActionClass.READ
    approval_scope = Scope.READ
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    def __init__(self) -> None:
        self.calls = 0

    def description(self) -> str:
        return "시험용 읽기 도구"

    def run(self, args, env) -> ToolResult:
        self.calls += 1
        return ToolResult(True, "읽음")


def raiser(exc):
    def step(request):
        raise exc
    return step


def kst(*args) -> datetime:
    return datetime(*args, tzinfo=SEOUL)


def scfg(**over) -> dict:
    raw = {"schedule": dict(DEFAULTS["schedule"], enabled=True)}
    raw["schedule"].update(over)
    return raw


def config(**over) -> Config:
    return Config(raw={**Config().raw, **scfg(**over)})


def workdir(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return ws


def make(store: ScheduleStore, tmp_path: Path, sid: str = "s1", schedule=None, **kw) -> Schedule:
    return store.save(Schedule(id=sid, name=sid, schedule=schedule or {"daily": "09:00"}, prompt=PROMPT,
                               workdir=str(workdir(tmp_path)), created_by="user_command", **kw))


def seed_cost(store: ScheduleStore, sid: str, when: datetime, cost: float, status: str = "completed") -> None:
    rid = run_id(when)
    store.claim_run(sid, rid, {"schedule_id": sid, "run_id": rid, "slot": when.astimezone(UTC).isoformat(),
                               "started_at": when.astimezone(UTC).isoformat(), "status": status, "cost_usd": cost})


def runner_for(store, model, clock, extra_tools=(), cfg=None):
    observer = Observer(ohbuba_home() / "state.db", clock)

    def tools():
        base = default_registry()
        return ToolRegistry([base.get(n) for n in base.names] + list(extra_tools))

    return UnattendedRunner(config=cfg or config(), model=model, observer=observer, store=store, clock=clock,
                            tools_factory=tools, sleep=lambda s: None), observer


def run_direct(tmp_path, clock, steps, *, extra_tools=(), **kw):
    store = ScheduleStore(ohbuba_home(), scfg())
    make(store, tmp_path, **kw)
    rid = "20261216T000000Z"
    store.claim_run("s1", rid, {"schedule_id": "s1", "run_id": rid, "status": "running"})
    model = FakeModel(steps)
    runner, observer = runner_for(store, model, clock, extra_tools)
    try:
        status = runner(store.load("s1"), {"schedule_id": "s1", "run_id": rid})
    finally:
        observer.close()
    return status, store.runs("s1")[0], model


# ---------------------------------------------------------------- 1회 상한
def test_run_cost_limit_stops_before_next_model_call(tmp_path, clock):
    reader = Reader()
    status, record, model = run_direct(tmp_path, clock, [
        tool_response(("fake_read", {}), input_tokens=150_000, output_tokens=10),  # 약 $0.30
        text_response("여기까지 오면 안 됨"),
    ], extra_tools=[reader], limits={"max_cost_usd": 0.25}, grace_level=0)  # 유예 수준 끔 = 기존 하드 한도(Rev 2.3)
    assert reader.calls == 1 and len(model.requests) == 1  # 다음 모델 호출 전(안전한 지점)에 멈춤
    assert status == "limit_stopped" and record["run_status"] == "cost_limit"
    assert record["cost_usd"] >= 0.25 and record["cost_allowance_by"] == "1회 비용 상한"


def test_step_limit_caps_tool_calls_even_within_one_response(tmp_path, clock):
    reader = Reader()
    status, record, model = run_direct(tmp_path, clock, [
        tool_response(("fake_read", {}), ("fake_read", {}), ("fake_read", {})),
        text_response("여기까지 오면 안 됨"),
    ], extra_tools=[reader], limits={"max_steps": 2})
    assert reader.calls == 2
    assert status == "limit_stopped" and record["run_status"] == "step_limit"


def test_failed_call_cost_is_counted_in_run_cost(tmp_path, clock):
    status, record, model = run_direct(tmp_path, clock, [
        raiser(ProviderError("서버 오류", "500", "재시도", kind=SERVER, status=500)),
        text_response("끝", input_tokens=100, output_tokens=10),
    ])
    rows = Observer(ohbuba_home() / "state.db", clock).rows("calls", session_id=record["session_id"])
    failed = [r for r in rows if r["purpose"] == "failed"]
    assert status == "completed" and failed and failed[0]["cost_usd"] > 0
    assert record["cost_usd"] == pytest.approx(sum(r["cost_usd"] or 0 for r in rows), abs=1e-6)
    assert record["cost_usd"] > max(r["cost_usd"] or 0 for r in rows if r["purpose"] != "failed")


# ---------------------------------------------------------------- 예약별·전체 상한
def test_per_schedule_daily_cap_skips_later_runs_and_notifies_once(tmp_path, clock):
    clock.t = kst(2026, 12, 16, 8, 59).timestamp()
    store = ScheduleStore(ohbuba_home(), scfg())
    make(store, tmp_path, schedule={"every": "30m"})
    seed_cost(store, "s1", kst(2026, 12, 16, 7, 0), 2.1)
    sch = Scheduler(store, clock, scfg())
    called = []
    sch.tick()
    results = []
    for _ in range(2):
        clock.advance(30 * 60)
        sch.tick()
        results.append(sch.run_next(lambda s, r: called.append(1) or "completed"))
    assert called == []
    assert [(r["status"], r["limit"]) for r in results] == [("skipped", "schedule_daily")] * 2
    assert [n["kind"] for n in store.notices()] == ["limit"]  # 같은 날에는 한 번만
    assert len([e for e in sch.events if e["kind"] == "limit"]) == 1
    [notice] = store.notices()
    assert notice["key"] == "schedule_daily:s1:2026-12-16" and "$2.10" in notice["text"] and "$$" not in notice["text"]


def test_per_schedule_monthly_cap(tmp_path, clock):
    clock.t = kst(2026, 12, 16, 8, 59).timestamp()
    store = ScheduleStore(ohbuba_home(), scfg())
    make(store, tmp_path)
    for day in range(1, 11):
        seed_cost(store, "s1", kst(2026, 12, day, 9, 0), 1.99)  # 하루 상한 아래, 달 합계 $19.9
    seed_cost(store, "s1", kst(2026, 11, 30, 9, 0), 5.0)  # 지난달은 세지 않는다
    sch = Scheduler(store, clock, scfg())
    sch.tick()
    clock.advance(120)
    sch.tick()
    assert sch.run_next(lambda s, r: "completed")["status"] == "completed"  # 19.9 < 20
    seed_cost(store, "s1", kst(2026, 12, 15, 9, 0), 0.2)
    clock.advance(24 * 3600)
    sch.tick()
    rec = sch.run_next(lambda s, r: "completed")
    assert (rec["status"], rec["limit"]) == ("skipped", "schedule_monthly")


def test_total_daily_cap_stops_every_schedule_for_the_day(tmp_path, clock):
    clock.t = kst(2026, 12, 16, 8, 59).timestamp()
    store = ScheduleStore(ohbuba_home(), scfg())
    make(store, tmp_path, "a")
    make(store, tmp_path, "b")
    seed_cost(store, "a", kst(2026, 12, 16, 1, 0), 1.9)
    seed_cost(store, "b", kst(2026, 12, 16, 2, 0), 1.9)
    make(store, tmp_path, "c")
    seed_cost(store, "c", kst(2026, 12, 16, 3, 0), 1.3)  # 합계 $5.1
    sch = Scheduler(store, clock, scfg())
    sch.tick()
    clock.advance(120)
    sch.tick()
    recs = [sch.run_next(lambda s, r: "completed") for _ in range(3)]
    assert {(r["status"], r["limit"]) for r in recs} == {("skipped", "total_daily")}
    assert len(store.notices()) == 1
    clock.advance(24 * 3600)  # 다음 날에는 다시 실행
    sch.tick()
    assert sch.run_next(lambda s, r: "completed")["status"] == "completed"


def test_allowance_is_the_smallest_remaining_cap(tmp_path):
    store = ScheduleStore(ohbuba_home(), scfg())
    sched = make(store, tmp_path)
    now = kst(2026, 12, 16, 12, 0)
    b = Budget(store, scfg())
    assert b.allowance(sched, now) == (1.0, "1회 비용 상한")
    seed_cost(store, "s1", kst(2026, 12, 16, 9, 0), 1.8)
    amount, why = b.allowance(sched, now)
    assert amount == pytest.approx(0.2) and why == "예약별 하루 상한의 남은 금액"


def test_runner_passes_remaining_allowance_to_the_run(tmp_path, clock):
    clock.t = kst(2026, 12, 16, 12, 0).timestamp()
    store = ScheduleStore(ohbuba_home(), scfg())
    make(store, tmp_path)
    make(store, tmp_path, "other")
    seed_cost(store, "other", kst(2026, 12, 16, 9, 0), 4.9)
    rid = "20261216T030000Z"
    store.claim_run("s1", rid, {"schedule_id": "s1", "run_id": rid, "status": "running"})
    runner, observer = runner_for(store, FakeModel([text_response("끝")]), clock)
    runner(store.load("s1"), {"schedule_id": "s1", "run_id": rid})
    observer.close()
    rec = store.runs("s1")[0]
    assert rec["cost_allowance_usd"] == pytest.approx(0.1) and rec["cost_allowance_by"] == "전체 예약 하루 상한의 남은 금액"


# ---------------------------------------------------------------- 연속 실패 자동 정지
def _cycle(sch, clock, result):
    clock.advance(30 * 60)
    sch.tick()
    return sch.run_next(lambda s, r: result)


def test_three_consecutive_failures_disable_the_schedule(tmp_path, clock):
    clock.t = kst(2026, 12, 16, 8, 59).timestamp()
    store = ScheduleStore(ohbuba_home(), scfg())
    make(store, tmp_path, schedule={"every": "30m"})
    sch = Scheduler(store, clock, scfg())
    sch.tick()
    statuses = ["error", "error", "approval_stopped"]
    recs = [_cycle(sch, clock, s) for s in statuses]
    assert store.load("s1").enabled is False and recs[-1].get("auto_disabled") is True
    assert [n["kind"] for n in store.notices()] == ["auto_disabled"]
    # 사용자가 다시 켜면 지난 실패는 세지 않는다
    sched = store.load("s1")
    sched.enabled = True
    store.save(sched)
    _cycle(sch, clock, "error")
    assert store.load("s1").enabled is True


def test_limit_stops_never_disable_and_keep_the_failure_count(tmp_path, clock):
    """Rev 2.13 S2: 한도 중지는 연속 실패에 세지 않고, 횟수를 0으로 되돌리지도 늘리지도 않는다."""
    clock.t = kst(2026, 12, 16, 8, 59).timestamp()
    store = ScheduleStore(ohbuba_home(), scfg())
    make(store, tmp_path, schedule={"every": "30m"})
    sch = Scheduler(store, clock, scfg())
    sch.tick()
    for _ in range(3):
        _cycle(sch, clock, "limit_stopped")
    assert store.load("s1").enabled is True and store.notices() == []
    assert consecutive_failures(store.runs("s1")) == 0 and consecutive_limit_stops(store.runs("s1")) == 3
    _cycle(sch, clock, "error")
    _cycle(sch, clock, "error")
    _cycle(sch, clock, "limit_stopped")  # 실패 2회 뒤 한도 중지: 실패 횟수는 그대로 2
    assert consecutive_failures(store.runs("s1")) == 2 and store.load("s1").enabled is True
    _cycle(sch, clock, "error")  # 일반 실패 3회째에서 꺼진다
    assert store.load("s1").enabled is False


def test_success_or_neutral_statuses_reset_or_do_not_count():
    recs = [{"run_id": f"2026121{i}T000000Z", "status": s} for i, s in
            enumerate(["error", "completed", "error", "missed", "skipped", "paused", "error"])]
    assert consecutive_failures(recs) == 2


# ---------------------------------------------------------------- 402 전체 정지
def test_402_from_fake_server_pauses_all_schedules_and_notifies_once(tmp_path, clock):
    hits = []

    def handler(request):
        hits.append(1)
        return httpx.Response(402, text='{"error":"balance exhausted"}')

    model = XaiModel(lambda force: "fake-token", client=httpx.Client(transport=httpx.MockTransport(handler)))
    clock.t = kst(2026, 12, 16, 8, 59).timestamp()
    store = ScheduleStore(ohbuba_home(), scfg())
    make(store, tmp_path, "a")
    make(store, tmp_path, "b")
    sch = Scheduler(store, clock, scfg())
    runner, observer = runner_for(store, model, clock)
    sch.tick()
    clock.advance(120)
    sch.tick()
    first = sch.run_next(runner)
    second = sch.run_next(runner)
    assert first["status"] == "paused" and first["pause_kind"] == "quota"
    assert second["status"] == "paused" and len(hits) == 1  # 둘째 예약은 서버를 다시 부르지 않음
    assert sch.paused() is not None
    clock.advance(24 * 3600)  # 다음 날 실행 시각도 실행하지 않고 기록만
    sch.tick()
    assert sch.run_next(runner) is None and len(hits) == 1
    assert {r["status"] for r in store.runs("a")} == {"paused"}
    assert [n["kind"] for n in store.notices()] == ["paused_all"]  # 알림은 한 번뿐
    assert len([e for e in sch.events if e["kind"] == "paused_all"]) == 1
    # 사용자가 /재개하면 풀린다
    rig = make_rig(tmp_path, [], clock=clock)
    text = handle_command("/재개", rig.kernel, rig.observer)
    assert "예약 실행도 다시 켰습니다" in text and sch.paused() is None
    observer.close()


def test_resume_without_paused_schedules_keeps_old_message(tmp_path):
    rig = make_rig(tmp_path, [])
    assert handle_command("/재개", rig.kernel, rig.observer) == "이어 갈 일시 정지된 작업이 없습니다."


# ---------------------------------------------------------------- 일일 예산 합산
def test_schedule_spend_counts_toward_the_daily_budget(tmp_path, clock):
    status, record, model = run_direct(tmp_path, clock, [text_response("끝", input_tokens=100_000)])
    rig = make_rig(tmp_path, [], clock=clock)
    info = rig.kernel.status_info()
    assert record["cost_usd"] > 0 and info.spend_usd == pytest.approx(record["cost_usd"], abs=1e-6)


def test_schedule_run_stops_when_daily_budget_is_used_up(tmp_path, clock):
    status, record, model = run_direct(tmp_path, clock, [
        tool_response(("fake_read", {}), input_tokens=100_000),
        text_response("여기까지 오면 안 됨"),
    ], extra_tools=[Reader()])
    # 위 실행이 쓴 비용보다 작은 일일 예산이면 예약 실행도 하루 상한에서 멈춘다
    store = ScheduleStore(ohbuba_home(), scfg())
    rid = "20261217T000000Z"
    store.claim_run("s1", rid, {"schedule_id": "s1", "run_id": rid, "status": "running"})
    cfg = Config(raw={**config().raw, "budget": {**Config().raw["budget"], "daily_usd": 0.01}})
    runner, observer = runner_for(store, FakeModel([text_response("x")]), clock, cfg=cfg)
    assert runner(store.load("s1"), {"schedule_id": "s1", "run_id": rid}) == "limit_stopped"
    observer.close()


# ---------------------------------------------------------------- 한 달 최악 비용과 설정
def test_worst_month_cost(tmp_path):
    store = ScheduleStore(ohbuba_home(), scfg())
    now = kst(2026, 12, 16, 12, 0)
    daily = make(store, tmp_path, "d")
    w = worst_month_usd(daily, scfg(), now)
    assert (w["runs"], w["raw_usd"], w["worst_month_usd"]) == (30, 30.0, 20.0)  # 월 상한으로 자름
    often = make(store, tmp_path, "e", schedule={"every": "30m"})
    w = worst_month_usd(often, scfg(), now)
    assert w["runs"] in (1439, 1440) and w["worst_month_usd"] == 20.0
    small = make(store, tmp_path, "f", schedule={"weekly": {"day": "mon", "at": "10:00"}}, limits={"max_cost_usd": 0.5})
    w = worst_month_usd(small, scfg(), now)
    assert w["worst_month_usd"] == pytest.approx(0.5 * w["runs"]) and w["runs"] in (4, 5)
    every_day_cap = worst_month_usd(make(store, tmp_path, "g", schedule={"every": "6h"}), scfg(per_schedule_monthly_usd=100), now)
    assert 60.0 <= every_day_cap["worst_month_usd"] <= 62.0  # 하루 4회 × $1을 하루 상한 $2로 자름(30일 창이 걸친 날 수만큼)


def test_new_config_keys_have_defaults_and_bounds():
    s = Config().raw["schedule"]
    assert (s["per_schedule_daily_usd"], s["per_schedule_monthly_usd"], s["total_daily_usd"],
            s["auto_disable_after_failures"]) == (2.0, 20.0, 5.0, 3)
    for key, bad in (("total_daily_usd", -1), ("auto_disable_after_failures", 0)):
        with pytest.raises(ConfigError):
            config_schema.validate({"schedule": {key: bad}}, known_roots=frozenset(DEFAULTS))
    assert Budget(None, {"schedule": {"total_daily_usd": "x"}}).total_daily == 5.0


def test_global_state_file_does_not_look_like_a_schedule(tmp_path, clock):
    store = ScheduleStore(ohbuba_home(), scfg())
    make(store, tmp_path)
    sch = Scheduler(store, clock, scfg())
    assert sch.pause_all("s1", "r", "quota") is True and sch.pause_all("s1", "r", "quota") is False
    assert [s.id for s in store.load_all()] == ["s1"]
    assert sch.resume_all() is True and sch.resume_all() is False


def test_limit_stop_line_names_the_reason_and_listing_shows_the_count():
    from ohbuba.schedule.present import one_line
    from ohbuba.schedule.runner import limit_reason
    from ohbuba.schedule.scheduler import STATUS_LABELS

    class S:
        limits = {"max_minutes": 25, "max_steps": 40}

    assert limit_reason(S(), None, "time_limit") == "시간 25분 초과"
    assert limit_reason(S(), None, "step_limit") == "단계 40회 초과"
    assert limit_reason(S(), None, "cost_limit") == "1회 비용 상한 초과"
    line = one_line("아침", {"status": "limit_stopped", "limit_note": "시간 25분 초과"}, STATUS_LABELS)
    assert "한도로 중지됨 · 시간 25분 초과" in line and STATUS_LABELS["limit_stopped"] == "한도 중지"
