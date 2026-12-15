"""2B-1: 예약 저장소와 스케줄러 중심(가짜 시계, 임시 HOME, 가짜 PATH, 모델 호출 없음)."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import yaml

from ohbuba import config_schema
from ohbuba.config import DEFAULTS
from ohbuba.errors import ConfigError
from ohbuba.safety.scope import is_protected_key
from ohbuba.schedule.scheduler import Scheduler, host_note, run_id
from ohbuba.schedule.spec import ScheduleError, parse
from ohbuba.schedule.store import Schedule, ScheduleStore

SEOUL = ZoneInfo("Asia/Seoul")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("PATH", str(fake_bin))


def kst(*args) -> datetime:
    return datetime(*args, tzinfo=SEOUL)


def set_clock(clock, when: datetime) -> None:
    clock.t = when.timestamp()


def cfg(**over):
    raw = {"schedule": dict(DEFAULTS["schedule"], enabled=True)}
    raw["schedule"].update(over)
    return raw


def make(store: ScheduleStore, sid: str, schedule: dict, workdir, **kw) -> Schedule:
    return store.save(Schedule(id=sid, name=sid, schedule=schedule, prompt="상태를 읽고 정리해줘",
                               workdir=str(workdir), created_by="user_command", **kw))


def kinds(events):
    return [(e["schedule_id"], e["kind"], e["text"]) for e in events]


def done(_sched, _record):
    return "completed"


# --- 일정 표현 ------------------------------------------------------------------------------------
def test_parser_next_three_runs_for_every_kind():
    after = kst(2026, 12, 16, 10, 0)  # 수요일
    cases = {
        "once": ({"once": "2026-12-20T09:00"}, [kst(2026, 12, 20, 9, 0)]),
        "daily": ({"daily": "09:00"}, [kst(2026, 12, 17, 9), kst(2026, 12, 18, 9), kst(2026, 12, 19, 9)]),
        "weekdays": ({"weekdays": "18:30"},
                     [kst(2026, 12, 16, 18, 30), kst(2026, 12, 17, 18, 30), kst(2026, 12, 18, 18, 30)]),
        "weekly": ({"weekly": {"day": "mon", "at": "06:30"}},
                   [kst(2026, 12, 21, 6, 30), kst(2026, 12, 28, 6, 30), kst(2027, 1, 4, 6, 30)]),
        "every": ({"every": "6h"}, [after + timedelta(hours=6 * i) for i in (1, 2, 3)]),
        "cron": ({"cron": "0 9 * * 1-5"}, [kst(2026, 12, 17, 9), kst(2026, 12, 18, 9), kst(2026, 12, 21, 9)]),
    }
    for name, (expr, want) in cases.items():
        got = parse(expr, "Asia/Seoul").next_runs(after, 3)
        assert got == [w.astimezone(UTC) for w in want], name
    # 평일 예약은 금요일 뒤 월요일로 넘어간다
    fri = parse({"weekdays": "18:30"}).next_runs(kst(2026, 12, 18, 19, 0), 1)
    assert fri == [kst(2026, 12, 21, 18, 30).astimezone(UTC)]


def test_cron_day_and_weekday_rule():
    # 일과 요일이 둘 다 정해지면 어느 쪽이든 맞으면 실행(표준 cron), 한쪽이 *이면 다른 쪽만 본다
    both = parse({"cron": "0 8 1 * mon"}).next_runs(kst(2026, 12, 16, 0, 0), 3)
    assert [t.astimezone(SEOUL).day for t in both] == [21, 28, 1]
    sunday = parse({"cron": "30 7 * * 0"}).next_runs(kst(2026, 12, 16, 0, 0), 2)
    assert [t.astimezone(SEOUL).weekday() for t in sunday] == [6, 6]
    assert parse({"cron": "*/15 * * * *"}).next_runs(kst(2026, 12, 16, 0, 1), 2)[1] == kst(2026, 12, 16, 0, 30)
    assert parse({"cron": "0 0 30 2 *"}).next_runs(kst(2026, 12, 16), 1) == []  # 없는 날짜


@pytest.mark.parametrize("expr", [
    {"daily": "25:00"}, {"daily": 540}, {"weekly": {"day": "funday", "at": "10:00"}}, {"weekly": "mon"},
    {"every": "10m"}, {"every": "29m"}, {"every": "6x"}, {"cron": "0 9 * *"}, {"cron": "61 * * * *"},
    {"once": "2026-12-20"}, {"once": "2026-12-20T09:00+09:00"}, {"monthly": "1"}, {"daily": "09:00", "every": "1h"},
    "daily 09:00",
])
def test_parser_rejects_bad_expressions(expr):
    with pytest.raises(ScheduleError):
        parse(expr)


def test_bad_timezone_rejected_and_minimum_interval():
    with pytest.raises(ScheduleError):
        parse({"daily": "09:00"}, "Mars/Base")
    assert parse({"every": "30m"}).every_min == 30
    assert parse({"every": "1d"}).every_min == 1440


def test_dst_gap_and_overlap_run_once():
    ny = "America/New_York"
    # 2026-03-08 02:30은 없는 시각: 전환 뒤(03:30 EDT)로 한 번
    gap = parse({"daily": "02:30"}, ny).next_runs(datetime(2026, 3, 7, 12, tzinfo=ZoneInfo(ny)), 2)
    assert [t.astimezone(ZoneInfo(ny)).strftime("%m-%d %H:%M") for t in gap] == ["03-08 03:30", "03-09 02:30"]
    # 2026-11-01 01:30은 두 번 있는 시각: 첫 번째 한 번만
    over = parse({"daily": "01:30"}, ny).next_runs(datetime(2026, 10, 31, 12, tzinfo=ZoneInfo(ny)), 3)
    assert len(set(over)) == 3
    assert [t.astimezone(ZoneInfo(ny)).day for t in over] == [1, 2, 3]


# --- 저장소 ----------------------------------------------------------------------------------------
def test_store_file_is_600_and_roundtrips(ohbuba_home, tmp_path):
    store = ScheduleStore(ohbuba_home, cfg())
    s = make(store, "daily-check", {"weekdays": "09:00"}, tmp_path)
    path = store.path("daily-check")
    assert path.exists() and s.limits == {"max_minutes": 15, "max_cost_usd": 1.0, "max_steps": 40}
    assert s.approval_scope == ["read"] and s.on_approval_needed == "stop" and s.memory == "read"
    assert s.notify == "always" and s.timezone == "Asia/Seoul" and s.enabled is True
    if os.name != "nt":
        assert oct(path.stat().st_mode & 0o777) == "0o600"
        assert oct(store.root.stat().st_mode & 0o777) == "0o700"
    again = store.load("daily-check")
    assert again.error is None and again.prompt == s.prompt and again.spec.kind == "weekdays"


def test_store_defaults_warnings_and_limits(ohbuba_home, tmp_path):
    store = ScheduleStore(ohbuba_home, cfg())
    store.root.mkdir(parents=True)
    store.path("odd").write_text(yaml.safe_dump({
        "id": "odd", "schedule": {"daily": "09:00"}, "prompt": "p", "workdir": str(tmp_path),
        "limits": {"max_minutes": 30, "max_cost_usd": 0, "max_steps": -1, "speed": 3},
        "approval_scope": ["read", "unknown", "admin", "reversible"], "memory": "write",
        "on_approval_needed": "ask", "notify": "loud", "mystery": 1}), encoding="utf-8")
    s = store.load("odd")
    assert s.error is None and s.runnable
    assert s.limits == {"max_minutes": 15, "max_cost_usd": 1.0, "max_steps": 40}  # 25 초과, 0, 음수 → 기본값
    assert s.approval_scope == ["read", "reversible"] and s.memory == "read"
    assert s.on_approval_needed == "stop" and s.notify == "always"
    text = "\n".join(s.warnings)
    for word in ("mystery", "speed", "max_minutes", "unknown", "admin", "memory", "notify"):
        assert word in text


def test_broken_file_disables_only_that_schedule(ohbuba_home, tmp_path):
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "good", {"daily": "09:00"}, tmp_path)
    store.path("broken").write_text("schedule: [unclosed\n", encoding="utf-8")
    store.path("noprompt").write_text("schedule: {daily: '09:00'}\nworkdir: /tmp\n", encoding="utf-8")
    store.path("fast").write_text(yaml.safe_dump({"schedule": {"every": "5m"}, "prompt": "p", "workdir": "/tmp"}),
                                  encoding="utf-8")
    by_id = {s.id: s for s in store.load_all()}
    assert by_id["good"].runnable
    for sid in ("broken", "noprompt", "fast"):
        assert not by_id[sid].runnable and by_id[sid].error


def test_enabled_schedule_cap(ohbuba_home, tmp_path):
    store = ScheduleStore(ohbuba_home, cfg(max_schedules=2))
    make(store, "a", {"daily": "09:00"}, tmp_path)
    make(store, "b", {"daily": "10:00"}, tmp_path)
    with pytest.raises(ScheduleError):
        make(store, "c", {"daily": "11:00"}, tmp_path)
    make(store, "d", {"daily": "11:00"}, tmp_path, enabled=False)  # 꺼진 예약은 셈에 넣지 않음


# --- 스케줄러: 정상, 놓침 4가지, 중복 방지 -----------------------------------------------------------------
def test_normal_run_once_per_slot(ohbuba_home, tmp_path, clock):
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "daily", {"daily": "09:00"}, tmp_path)
    set_clock(clock, kst(2026, 12, 16, 8, 0))
    sch = Scheduler(store, clock, cfg())
    assert sch.tick() == []
    clock.advance(3600 + 10)
    assert kinds(sch.tick()) == [("daily", "queued", "대기열에 들어감")]
    assert sch.tick() == []  # 같은 칸이 다시 들어오지 않음
    rec = sch.run_next(done)
    assert rec["status"] == "completed" and rec["run_id"] == "20261216T000000Z"
    clock.advance(60)
    assert sch.tick() == [] and sch.run_next(done) is None
    assert store.read_state("daily")["next"].startswith("2026-12-17T00:00")


def test_missed_within_grace_runs_late(ohbuba_home, tmp_path, clock):
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "daily", {"daily": "09:00"}, tmp_path)
    set_clock(clock, kst(2026, 12, 16, 8, 0))
    Scheduler(store, clock, cfg()).tick()  # 다음 실행 시각을 저장하고 프로세스가 멈췄다
    set_clock(clock, kst(2026, 12, 16, 9, 20))  # 20분 늦게 다시 켜짐(유예 30분 안)
    sch = Scheduler(store, clock, cfg())
    assert sch.recover() == []
    assert kinds(sch.tick()) == [("daily", "queued", "늦게 실행됨")]
    assert sch.run_next(done)["late"] is True


def test_missed_beyond_grace_is_recorded_not_run(ohbuba_home, tmp_path, clock):
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "daily", {"daily": "09:00"}, tmp_path)
    set_clock(clock, kst(2026, 12, 16, 8, 0))
    Scheduler(store, clock, cfg()).tick()
    set_clock(clock, kst(2026, 12, 16, 9, 40))
    sch = Scheduler(store, clock, cfg())
    assert kinds(sch.tick()) == [("daily", "missed", "1회 놓침")]
    assert not sch.queue and sch.run_next(done) is None
    assert [r["status"] for r in store.runs("daily")] == ["missed"]


def test_many_missed_skipped_together(ohbuba_home, tmp_path, clock):
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "daily", {"daily": "09:00"}, tmp_path)
    set_clock(clock, kst(2026, 12, 16, 8, 0))
    Scheduler(store, clock, cfg()).tick()
    set_clock(clock, kst(2026, 12, 18, 9, 10))  # 3일치(16, 17, 18일)를 놓침. 마지막은 유예 안이어도 몰아서 실행하지 않음
    sch = Scheduler(store, clock, cfg())
    assert kinds(sch.tick()) == [("daily", "missed", "3회 놓침")]
    assert not sch.queue
    (rec,) = store.runs("daily")
    assert rec["missed_count"] == 3 and rec["first_missed"].startswith("2026-12-16T00:00")
    assert store.read_state("daily")["next"].startswith("2026-12-19T00:00")


def test_restart_during_run_marks_interrupted_and_never_reruns(ohbuba_home, tmp_path, clock):
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "daily", {"daily": "09:00"}, tmp_path)
    set_clock(clock, kst(2026, 12, 16, 8, 59, 50))
    sch = Scheduler(store, clock, cfg())
    sch.tick()
    clock.advance(20)
    sch.tick()

    class Crash(BaseException):
        pass

    def crash(_s, _r):
        raise Crash  # 프로세스가 죽은 것처럼 실행 도중 빠져나감(기록은 running으로 남음)

    with pytest.raises(Crash):
        sch.run_next(crash)
    assert store.runs("daily")[0]["status"] == "running"
    clock.advance(120)
    again = Scheduler(store, clock, cfg())  # 재시작
    assert kinds(again.recover()) == [("daily", "interrupted", "실행 도중 멈춰 중단됨으로 기록(다시 실행하지 않음)")]
    assert again.tick() == [] and not again.queue
    assert [r["status"] for r in store.runs("daily")] == ["interrupted"]


def test_restart_with_queued_run_resumes_once(ohbuba_home, tmp_path, clock):
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "daily", {"daily": "09:00"}, tmp_path)
    set_clock(clock, kst(2026, 12, 16, 8, 59, 50))
    sch = Scheduler(store, clock, cfg())
    sch.tick()
    clock.advance(20)
    sch.tick()
    assert len(sch.queue) == 1  # 시작 전에 프로세스가 멈췄다
    clock.advance(300)
    again = Scheduler(store, clock, cfg())
    again.recover()
    assert len(again.queue) == 1 and again.tick() == []
    assert again.run_next(done)["status"] == "completed"
    assert again.run_next(done) is None
    assert len(store.runs("daily")) == 1


def test_same_slot_never_duplicated(ohbuba_home, tmp_path, clock):
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "daily", {"daily": "09:00"}, tmp_path)
    set_clock(clock, kst(2026, 12, 16, 8, 0))
    a, b = Scheduler(store, clock, cfg()), Scheduler(store, clock, cfg())
    a.tick()
    set_clock(clock, kst(2026, 12, 16, 9, 0, 5))
    store.write_state("daily", {"next": kst(2026, 12, 16, 9).astimezone(UTC).isoformat()})
    events = a.tick()
    store.write_state("daily", {"next": kst(2026, 12, 16, 9).astimezone(UTC).isoformat()})  # 상태를 되돌려도
    events += b.tick()
    assert len([e for e in events if e["kind"] == "queued"]) == 1
    # 시계가 뒤로 갔다가 다시 와도 같은 칸은 한 번
    a.run_next(done)
    set_clock(clock, kst(2026, 12, 16, 8, 30))
    assert a.tick() == []
    set_clock(clock, kst(2026, 12, 16, 9, 0, 30))
    assert a.tick() == []
    assert len(store.runs("daily")) == 1


def test_dst_overlap_runs_once_in_scheduler(ohbuba_home, tmp_path, clock):
    ny = ZoneInfo("America/New_York")
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "ny", {"daily": "01:30"}, tmp_path, timezone="America/New_York")
    set_clock(clock, datetime(2026, 11, 1, 0, 0, tzinfo=ny))
    sch = Scheduler(store, clock, cfg())
    sch.tick()
    queued = 0
    for _ in range(4 * 60 * 2):  # 4시간을 30초씩
        clock.advance(30)
        queued += len([e for e in sch.tick() if e["kind"] == "queued"])
        sch.run_next(done)
    assert queued == 1


# --- 대기열과 기타 ---------------------------------------------------------------------------------------
def test_queue_one_at_a_time_cap_and_user_priority(ohbuba_home, tmp_path, clock):
    store = ScheduleStore(ohbuba_home, cfg())
    for i in range(7):
        make(store, f"s{i}", {"daily": "09:00"}, tmp_path)
    set_clock(clock, kst(2026, 12, 16, 8, 59, 50))
    sch = Scheduler(store, clock, cfg())
    sch.tick()
    clock.advance(20)
    events = sch.tick()
    assert len([e for e in events if e["kind"] == "queued"]) == 5
    skipped = [e for e in events if e["kind"] == "skipped"]
    assert len(skipped) == 2 and "대기열이 가득 참" in skipped[0]["text"]
    assert sch.run_next(done, user_busy=True) is None and len(sch.queue) == 5  # 사용자 작업이 먼저

    seen = []

    def nested(s, _r):
        seen.append(sch.run_next(done))  # 실행 중에는 다른 예약이 시작되지 않음
        return "completed"

    assert sch.run_next(nested)["status"] == "completed"
    assert seen == [None] and len(sch.queue) == 4


def test_same_schedule_still_running_skips_next(ohbuba_home, tmp_path, clock):
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "every", {"every": "30m"}, tmp_path)
    set_clock(clock, kst(2026, 12, 16, 8, 0))
    sch = Scheduler(store, clock, cfg())
    sch.tick()
    clock.advance(30 * 60 + 5)
    sch.tick()
    events = []

    def slow(_s, _r):
        clock.advance(30 * 60)
        events.extend(sch.tick())
        return "completed"

    sch.run_next(slow)
    assert [e["kind"] for e in events] == ["skipped"] and "실행 중" in events[0]["text"]


def test_once_disables_after_run_and_when_missed(ohbuba_home, tmp_path, clock):
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "one", {"once": "2026-12-20T09:00"}, tmp_path)
    make(store, "late", {"once": "2026-12-16T07:00"}, tmp_path)  # 이미 1시간 지남(유예 밖)
    set_clock(clock, kst(2026, 12, 16, 8, 0))
    sch = Scheduler(store, clock, cfg())
    assert kinds(sch.tick()) == [("late", "missed", "1회 놓침")]
    assert store.load("late").enabled is False
    set_clock(clock, kst(2026, 12, 20, 9, 0, 15))
    sch.tick()
    assert sch.run_next(done)["status"] == "completed"
    assert store.load("one").enabled is False
    clock.advance(86400 * 400)
    assert sch.tick() == []


def test_missing_workdir_and_disabled_switch(ohbuba_home, tmp_path, clock):
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "gone", {"daily": "09:00"}, tmp_path / "nowhere")
    set_clock(clock, kst(2026, 12, 16, 8, 59, 50))
    off = Scheduler(store, clock, {"schedule": dict(DEFAULTS["schedule"])})  # 기본은 꺼짐
    assert off.enabled is False and off.tick() == [] and not store.read_state("gone")
    sch = Scheduler(store, clock, cfg())
    sch.tick()
    clock.advance(20)
    sch.tick()
    rec = sch.run_next(done)
    assert rec["status"] == "skipped" and rec["note"] == "작업 폴더를 찾지 못했습니다"


def test_runner_error_and_expiry(ohbuba_home, tmp_path, clock):
    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "err", {"daily": "09:00"}, tmp_path)
    make(store, "old", {"daily": "09:00"}, tmp_path, expires="2026-12-15")
    set_clock(clock, kst(2026, 12, 16, 8, 59, 50))
    sch = Scheduler(store, clock, cfg())
    sch.tick()
    clock.advance(20)
    assert [e["schedule_id"] for e in sch.tick()] == ["err"]

    def boom(_s, _r):
        raise RuntimeError("fake failure")

    rec = sch.run_next(boom)
    assert rec["status"] == "error" and rec["error"] == "RuntimeError"


# --- 설정 ---------------------------------------------------------------------------------------------
def test_config_defaults_off_unknown_keys_warn_and_protected():
    d = config_schema.defaults()["schedule"]
    assert d["enabled"] is False and d["catchup_grace_min"] == 30 and d["max_queue"] == 5
    assert d["default_limits"] == {"max_minutes": 15, "max_cost_usd": 1.0, "max_steps": 40}
    assert (d["default_on_approval_needed"], d["default_memory"], d["default_notify"]) == ("stop", "read", "always")
    warnings = config_schema.validate({"schedule": {"enabled": True, "bogus": 1}})
    assert any("schedule.bogus" in w for w in warnings)
    with pytest.raises(ConfigError):
        config_schema.validate({"schedule": {"min_interval_min": 5}})
    with pytest.raises(ConfigError):
        config_schema.validate({"schedule": {"default_limits": {"max_minutes": 26}}})
    assert is_protected_key("schedule.enabled") and is_protected_key("schedule.default_limits.max_cost_usd")


def test_run_id_and_host_note():
    assert run_id(kst(2026, 12, 16, 9)) == "20261216T000000Z"
    assert host_note("darwin") is None
    assert "실행 중일 때만" in host_note("linux") and "실행 중일 때만" in host_note("win32")
