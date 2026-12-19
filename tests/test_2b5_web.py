"""2B-5: 웹 예약 탭, 상단 상태 '예약 실행 중', 설정 화면 항목, doctor 점검(가짜 시계, 임시 HOME, 가짜 PATH, 실제 모델 호출 없음).

통과 기준(설계 2-B 구현 단계 2B-5):
- 화면에서 모든 조작이 됨(목록, 만들기, 켜기/끄기, 지금 실행, 수정, 삭제, 실행 기록, 읽지 않은 결과)
- 없는 값이 기본값으로 동작
- 기존 1단계·2-A 시험이 후퇴하지 않음(전체 시험으로 확인)
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from fakes import FakeClock
from ohbuba.config import DEFAULTS, Config, ohbuba_home
from ohbuba.schedule import commands as sched_commands
from ohbuba.schedule.doctor import SERVICE_ID, mark_alive, schedule_checks, service_state
from ohbuba.schedule.runner import ScheduleLoop, UnattendedRunner
from ohbuba.schedule.scheduler import Scheduler
from ohbuba.schedule.store import Schedule, ScheduleStore
from ohbuba.schedule.unattended import UnattendedApprover
from ohbuba.schedule.web_api import ScheduleWeb
from test_web import Rig

SEOUL = ZoneInfo("Asia/Seoul")
PROMPT = "어제 이후 바뀐 커밋과 CI 상태를 읽고 문제만 한 줄씩 정리해줘. 파일은 고치지 마."
STATIC = Path(__file__).resolve().parents[1] / "src" / "ohbuba" / "gateway" / "web" / "static"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("PATH", str(fake_bin))
    sched_commands.clear_service()
    yield
    sched_commands.clear_service()


@pytest.fixture
def clock():
    c = FakeClock()
    c.t = datetime(2026, 12, 16, 15, 0, tzinfo=SEOUL).timestamp()
    return c


def scfg(**over) -> dict:
    raw = {"schedule": dict(DEFAULTS["schedule"], enabled=True)}
    raw["schedule"].update(over)
    return raw


def store(cfg=None) -> ScheduleStore:
    return ScheduleStore(ohbuba_home(), cfg or scfg())


def make(st: ScheduleStore, tmp_path: Path, sid: str = "s1", **kw) -> Schedule:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    kw.setdefault("schedule", {"daily": "09:00"})
    return st.save(Schedule(id=sid, name=kw.pop("name", "매일 점검"), prompt=PROMPT, workdir=str(ws),
                            created_by="user_command", **kw))


@pytest.fixture
def web(tmp_path, clock):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    cfg = scfg()
    rig = Rig(clock=clock)
    rig.adapter.schedule_fn = ScheduleWeb(lambda: cfg, home=ohbuba_home, workdir=lambda: str(ws), clock=clock)
    rig.login()
    rig.cfg = cfg
    yield rig
    rig.close()


def get(rig, path="/api/schedules"):
    resp, raw = rig.req("GET", path)
    return resp.status, json.loads(raw)


def post(rig, body, *, csrf=True):
    if csrf:
        body = dict(body, csrf=get(rig)[1]["csrf"])
    resp, raw = rig.req("POST", "/api/schedules", body)
    return resp.status, json.loads(raw)


def as_remote(monkeypatch):
    from ohbuba.gateway.web import server as srv
    monkeypatch.setattr(srv, "is_loopback", lambda addr: False)  # 같은 와이파이의 다른 기기에서 온 것처럼


def finish(st, sid, rid, status, **extra):
    st.claim_run(sid, rid, {"schedule_id": sid, "run_id": rid, "slot": "2026-12-16T00:00:00+00:00",
                            "started_at": "2026-12-16T00:00:00+00:00", "status": status,
                            "ended_at": "2026-12-16T00:01:00+00:00", **extra})


# ---------------------------------------------------------------- 만들기: 미리보기(카드) → 저장, 빈 칸은 기본값
def test_create_from_screen_preview_then_save_and_missing_values_use_defaults(web):
    fields = {"name": "아침 점검", "schedule": "평일 09:00", "prompt": PROMPT}
    status, prev = post(web, {"op": "preview", "fields": fields})
    assert status == 200 and prev["ok"]
    assert PROMPT in prev["card"] and "다음 3회" in prev["card"] and "최악의 경우 한 달 비용" in prev["card"]
    assert "15분" in prev["card"] and "$1" in prev["card"] and "40단계" in prev["card"]  # 설정 기본값
    assert store().load_all() == []  # 미리보기만으로는 저장하지 않는다
    status, out = post(web, {"op": "save", "fields": fields, "hash": prev["hash"], "new_id": prev["id"]})
    assert status == 200 and out["ok"], out
    s = store().load(out["id"])
    assert s.prompt == PROMPT and s.schedule == {"weekdays": "09:00"} and s.created_by == "user_command"
    assert s.limits == {"max_minutes": 15, "max_cost_usd": 1.0, "max_steps": 40}
    assert s.approval_scope == ["read"] and s.notify == "always" and s.memory == "read" and s.on_approval_needed == "stop"
    assert s.timezone == "Asia/Seoul" and store().verify(s.id) is None  # 해시·created_by 기록까지


def test_save_needs_matching_preview_and_csrf(web):
    fields = {"name": "아침 점검", "schedule": "매일 21:30", "prompt": PROMPT, "max_minutes": "5", "max_cost_usd": "0.5"}
    _, prev = post(web, {"op": "preview", "fields": fields})
    status, out = post(web, {"op": "save", "fields": dict(fields, prompt=PROMPT + " 그리고 지워"), "hash": prev["hash"],
                             "new_id": prev["id"]})
    assert status == 400 and "미리보기" in out["error"]
    status, _ = post(web, {"op": "save", "fields": fields, "hash": prev["hash"], "new_id": prev["id"]}, csrf=False)
    assert status == 403
    assert store().load_all() == []
    status, out = post(web, {"op": "save", "fields": fields, "hash": prev["hash"], "new_id": prev["id"]})
    assert status == 200 and store().load(out["id"]).limits["max_minutes"] == 5


@pytest.mark.parametrize("bad", [{"max_minutes": "40"}, {"notify": "loud"}, {"scope": "everything"},
                                 {"schedule": "언젠가"}, {"max_cost_usd": "lots"}, {"timezone": "Mars/Base"}])
def test_bad_values_are_rejected_not_replaced_by_defaults(web, bad):
    fields = {"name": "아침 점검", "schedule": "매일 09:00", "prompt": PROMPT, **bad}
    status, out = post(web, {"op": "preview", "fields": fields})
    assert status == 400 and out["error"]
    assert store().load_all() == []


def test_list_shows_status_next_last_unread_and_choices(web, tmp_path):
    st = store()
    make(st, tmp_path)
    finish(st, "s1", "20261216T000000Z", "completed", result="모두 정상", unread=True)
    status, r = get(web)
    assert status == 200 and r["feature_enabled"] and r["unread_total"] == 1
    it = r["items"][0]
    assert it["name"] == "매일 점검" and it["enabled"] and it["next"] and it["last"]["label"] == "완료"
    assert it["unread"] == 1 and it["prompt"] == PROMPT and it["scope_choice"] == "read"
    assert r["choices"]["max_minutes"] == [5, 15, 25] and r["choices"]["max_cost_usd"] == [0.5, 1.0, 2.0]
    assert r["choices"]["scope"] == {"read": "읽기만", "write": "파일 수정 포함"}
    assert r["defaults"]["max_minutes"] == 15 and r["defaults"]["notify"] == "always"


# ---------------------------------------------------------------- 수정, 켜기/끄기, 삭제, 지금 실행, 기록
def test_edit_from_screen_changes_limits_and_scope_and_keeps_never_scopes_with_note(web, tmp_path):
    st = store()
    make(st, tmp_path, approval_scope=["read", "irreversible"])
    _, r = get(web)
    assert r["items"][0]["never"] == ["irreversible"]
    fields = {"max_minutes": "25", "max_cost_usd": "2", "scope": "write"}
    _, prev = post(web, {"op": "preview", "id": "s1", "fields": fields})
    assert "예약 실행에서 하지 않습니다" in prev["card"] and prev["never"] == ["irreversible"]
    assert prev["needs_nongit_ack"] is True  # 시험 폴더는 git이 아님(2-B 후속 #5)
    status, out = post(web, {"op": "save", "id": "s1", "fields": fields, "hash": prev["hash"], "nongit_ack": True})
    assert status == 200 and "예약 실행에서는 하지 않습니다" in out["message"]
    s = st.load("s1")
    assert s.limits["max_minutes"] == 25 and s.limits["max_cost_usd"] == 2.0 and s.prompt == PROMPT
    assert s.approval_scope == ["read", "reversible", "irreversible"]  # 조용히 지우지 않는다
    fields = {"scope": "read", "drop_never": True}  # 사용자가 화면에서 직접 뺄 때만 뺀다
    _, prev = post(web, {"op": "preview", "id": "s1", "fields": fields})
    post(web, {"op": "save", "id": "s1", "fields": fields, "hash": prev["hash"]})
    assert st.load("s1").approval_scope == ["read"] and st.verify("s1") is None


def test_pause_resume_delete_and_run_now(web, tmp_path, clock):
    st = store()
    make(st, tmp_path)
    assert post(web, {"op": "pause", "id": "s1"})[1]["ok"] and not st.load("s1").enabled
    assert post(web, {"op": "resume", "id": "s1"})[1]["ok"] and st.load("s1").enabled
    out = post(web, {"op": "run", "id": "s1"})[1]
    assert out["ok"] is False and "켜져 있지 않아" in out["message"]  # 예약 실행기가 없으면 솔직하게
    sched = Scheduler(st, clock, scfg())
    sched_commands.set_service(ScheduleLoop(sched, lambda s, r: "completed"))
    out = post(web, {"op": "run", "id": "s1"})[1]
    assert out["ok"] and "대기열" in out["message"]
    rec = sched.run_next(lambda s, r: "completed")
    assert rec["trigger"] == "manual" and rec["status"] == "completed"
    finish(st, "s1", "20261215T000000Z", "error", result="실패")
    assert post(web, {"op": "delete", "id": "s1"})[1]["ok"]
    assert not st.path("s1").exists() and st.runs("s1")  # 실행 기록은 남는다
    assert post(web, {"op": "pause", "id": "s1"})[0] == 400


def test_history_shows_runs_and_result_and_marks_read_locally(web, tmp_path):
    st = store()
    make(st, tmp_path)
    finish(st, "s1", "20261216T000000Z", "completed", result="CI 실패 1건: lint", unread=True)
    status, h = get(web, "/api/schedules/history?id=s1")
    assert status == 200 and h["runs"][0]["result"] == "CI 실패 1건: lint" and h["marked_read"] == 1
    assert get(web)[1]["unread_total"] == 0


def test_hand_edited_file_is_confirmed_from_screen(web, tmp_path):
    st = store()
    make(st, tmp_path)
    p = st.path("s1")
    p.write_text(p.read_text(encoding="utf-8").replace("고치지 마.", "고치지 마. 직접 덧붙임"), encoding="utf-8")
    item = get(web)[1]["items"][0]
    assert item.get("unverified"), item
    assert post(web, {"op": "resume", "id": "s1"})[1]["ok"] is False  # 확인 전에는 켜지지 않는다
    _, prev = post(web, {"op": "confirm_preview", "id": "s1"})
    assert "직접 덧붙임" in prev["card"]
    status, out = post(web, {"op": "confirm_save", "id": "s1", "hash": prev["hash"]})
    assert status == 200 and out["ok"] and st.verify("s1") is None


# ---------------------------------------------------------------- 원격(같은 와이파이의 다른 기기)
def test_remote_reads_runs_and_pauses_but_cannot_change_settings(web, tmp_path, monkeypatch):
    st = store()
    make(st, tmp_path)
    finish(st, "s1", "20261216T000000Z", "completed", result="자세한 결과 본문", unread=True)
    as_remote(monkeypatch)
    _, r = get(web)
    assert r["remote"] and "prompt" not in r["items"][0]
    _, h = get(web, "/api/schedules/history?id=s1")
    assert "result" not in h["runs"][0] and h["marked_read"] == 0 and h["note"]
    assert st.runs("s1")[-1]["unread"] is True  # 원격에서 한 줄만 봤으면 읽음으로 바꾸지 않는다
    assert post(web, {"op": "pause", "id": "s1"})[0] == 200
    for op in ({"op": "resume", "id": "s1"}, {"op": "delete", "id": "s1"},
               {"op": "preview", "fields": {"name": "x", "schedule": "매일 09:00", "prompt": "p"}},
               {"op": "save", "id": "s1", "fields": {}, "hash": "x"}, {"op": "confirm_preview", "id": "s1"}):
        status, out = post(web, op)
        assert status == 403 and "이 컴퓨터에서" in out["error"]
    assert st.path("s1").exists() and not st.load("s1").enabled


def test_unknown_op_and_bad_id_are_refused(web):
    assert post(web, {"op": "chmod"})[0] == 400
    assert post(web, {"op": "pause", "id": "../config"})[0] == 400


# ---------------------------------------------------------------- 상단 상태와 진행 줄
def test_top_status_says_schedule_running_and_progress_line_is_reused(web, tmp_path, clock):
    gw = web.gw
    assert web.server.agent_state()["label"] == "Ready"
    sched = make(store(), tmp_path, name="아침 점검")
    seen = []
    gw.progress_listeners.append(lambda step, steps: seen.append((step["kind"], step["text"])))
    UnattendedRunner._progress_begin(SimpleNamespace(gateway=gw), sched)
    assert web.server.agent_state() == {"label": "On", "reason": "예약 실행 중: 아침 점검"}
    approver = UnattendedApprover(sched, ohbuba_home=ohbuba_home(), gateway=gw,
                                  policy=Config(raw={**Config().raw, **scfg()}).approval_policy(), clock=clock)
    approver.progress_event("tool", "git log 읽기")
    UnattendedRunner._progress_end(SimpleNamespace(gateway=gw), sched)
    assert seen[0] == ("start", "예약 실행 시작: 아침 점검") and ("tool", "git log 읽기") in seen
    assert seen[-1][0] == "done" and gw.schedule_running is None
    approver.progress_event("tool", "끝난 뒤")  # 예약이 끝난 뒤에는 사용자 진행 줄에 섞지 않는다
    assert ("tool", "끝난 뒤") not in seen
    assert web.server.agent_state()["label"] == "Ready"


# ---------------------------------------------------------------- 화면 파일, 설정 화면
def test_static_screen_has_schedule_tab_and_settings_group():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    for needle in ('id="sb-schedule"', 'id="panel-schedule"', 'id="sch-list"', 'id="sf-minutes"', 'id="sf-cost"',
                   'value="read"', 'value="write"', "파일 수정 포함", 'id="sp-save"', 'id="sh-list"'):
        assert needle in html, needle
    for needle in ('"/api/schedules"', '"preview"', '"save"', '"run"', '"pause"', '"resume"', '"delete"',
                   '"confirm_save"', '["예약", ["schedule."]]', '"schedule.enabled"', "#schedule=", '"/api/commands"'):
        assert needle in js, needle
    from ohbuba.commands import slash_menu

    assert "/예약" in [head for head, _ in slash_menu()]  # `/` 제안 목록은 명령 등록부에서 받는다(점검 A 낮음 4-18)
    assert "http://" not in html and "https://" not in js  # 외부 자원 없음(CSP 유지)


def test_settings_screen_reads_schedule_keys_with_defaults(web):
    resp, raw = web.req("GET", "/api/config")
    values = json.loads(raw)["values"]
    assert values["schedule.enabled"] is False  # config.yaml에 없으면 기본값
    assert values["schedule.digest_time"] == "21:00" and values["schedule.default_limits.max_minutes"] == 15
    assert values["schedule.default_notify"] == "always"


# ---------------------------------------------------------------- doctor
def test_doctor_off_and_no_files_is_ok():
    out = schedule_checks(ohbuba_home(), {"schedule": dict(DEFAULTS["schedule"])})
    assert out == [("ok", "예약", "꺼져 있음(schedule.enabled: false)", "")]


def test_doctor_reports_service_file_format_and_many_failures(tmp_path):
    st = store()
    make(st, tmp_path)
    make(st, tmp_path, sid="s2", name="두 번째")
    (st.root / "broken.yaml").write_text("id: broken\nname: [\n", encoding="utf-8")
    p = st.path("s2")
    p.write_text(p.read_text(encoding="utf-8").replace("고치지 마.", "고치지 마. 직접 덧붙임"), encoding="utf-8")
    for i, status in enumerate(["error", "limit_stopped", "approval_stopped"]):
        finish(st, "s1", f"2026121{i}T000000Z", status)
    now = datetime(2026, 12, 16, 6, 0, tzinfo=UTC)
    out = schedule_checks(ohbuba_home(), scfg(), now=now)
    names = {(lv, name) for lv, name, _, _ in out}
    assert ("warn", "예약 실행기") in names  # 표시가 없으면 꺼진 것으로
    assert ("fail", "예약 파일 형식") in names
    assert ("warn", "예약 파일 확인") in names
    assert ("warn", "실패가 많은 예약") in names
    mark_alive(st, now - timedelta(seconds=30), 30)
    out = schedule_checks(ohbuba_home(), scfg(), now=now)
    assert ("ok", "예약 실행기", "예약 실행기가 동작 중입니다", "") in out
    assert service_state(st, now + timedelta(hours=1))[0] is False


def test_doctor_warns_when_schedules_exist_but_feature_off(tmp_path):
    st = store()
    make(st, tmp_path)
    out = schedule_checks(ohbuba_home(), {"schedule": dict(DEFAULTS["schedule"])})
    assert out[0][0] == "warn" and "꺼져 있어" in out[0][2]


def test_loop_marks_alive_on_tick_and_stopped_on_exit(tmp_path, clock):
    st = store()
    make(st, tmp_path)
    loop = ScheduleLoop(Scheduler(st, clock, scfg()), lambda s, r: "completed", monotonic=lambda: 0.0)
    loop.step()
    now = datetime.fromtimestamp(clock.time(), UTC)
    assert st.read_state(SERVICE_ID)["running"] is True and service_state(st, now)[0] is True
    loop.stop()
    assert service_state(st, now) == (False, "예약 실행기가 꺼져 있습니다(웹 서버가 종료됨)")


def test_run_doctor_includes_schedule_checks(tmp_path, monkeypatch):
    from ohbuba import setup_commands

    calls = []
    monkeypatch.setattr("ohbuba.schedule.doctor.schedule_checks",
                        lambda home, raw, now=None: calls.append(home) or [("warn", "예약 실행기", "꺼짐", "켜세요")])
    import io

    ctx = setup_commands.SetupContext(out=io.StringIO(), inp=io.StringIO(), config_path=tmp_path / "config.yaml",
                                      offline=True)
    checks = setup_commands.run_doctor(ctx)
    assert calls and any(c.name == "예약 실행기" and c.message == "꺼짐" for c in checks)
    assert os.environ["PATH"].endswith("fakebin")
