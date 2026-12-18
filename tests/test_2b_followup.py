"""2-B 후속: 꺼 둔 예약의 직접 실행(결정 #4)과 비git 폴더의 '파일 수정 포함'(결정 #5).

가짜 모델, 가짜 시계, 임시 HOME, 가짜 PATH(git 없음 = 비git 폴더), 실제 모델 호출 없음.

#4 직접 실행('지금 실행', /예약 실행)도
- 예약 파일 해시·created_by를 확인하고, 조작됐거나 확인되지 않은 파일은 실행하지 않는다
- 예약별 하루·월, 전체 하루 비용 상한과 일일 예산에 합산되고, 1회 비용·단계·시간 상한을 지킨다
#5 비git 작업 폴더에서 reversible을 허용하려면
- 저장할 때 경고 카드로 한 번 명시적으로 확인받고 그 사실을 예약 파일(해시 대상)에 남긴다
- 실행 시작 때 폴더가 git이 아니고 확인 기록이 없으면 읽기만 허용하고 이유를 기록한다
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from fakes import FakeClock
from ohbuba.commands import handle_command
from ohbuba.config import DEFAULTS, Config, ohbuba_home
from ohbuba.gitutil import GitResult
from ohbuba.models.fake import FakeModel, text_response, tool_response
from ohbuba.observe import Observer
from ohbuba.safety.scope import Scope
from ohbuba.schedule import commands as sched_commands
from ohbuba.schedule import limits as schedule_limits
from ohbuba.schedule import nongit
from ohbuba.schedule import runner as runner_mod
from ohbuba.schedule.doctor import schedule_checks
from ohbuba.schedule.limits import Budget
from ohbuba.schedule.nongit import CONFIRMED_NOTE, NONGIT_WARNING, RUN_NOTE
from ohbuba.schedule.runner import ScheduleLoop, UnattendedRunner
from ohbuba.schedule.scheduler import Scheduler, run_id
from ohbuba.schedule.store import Schedule, ScheduleStore
from ohbuba.schedule.web_api import ScheduleWeb
from ohbuba.tools.base import ToolRegistry
from ohbuba.tools.registry import default_registry
from test_2b2_unattended import FakeTool
from test_2b4_commands import rig_for

SEOUL = ZoneInfo("Asia/Seoul")
PROMPT = "상태를 읽고 정리해줘. 파일은 고치지 마."


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("PATH", str(fake_bin))  # git이 없으므로 모든 폴더가 비git
    # 하루·달 경계는 컴퓨터 시간대 자정이다(점검 B C10). 이 시험들은 서울에 있는 컴퓨터를 가정한다
    monkeypatch.setattr(schedule_limits, "computer_zone", lambda now: SEOUL)
    monkeypatch.setitem(nongit._GIT, "runner", None)
    sched_commands.clear_service()
    yield
    sched_commands.clear_service()


@pytest.fixture
def clock():
    c = FakeClock()
    c.t = datetime(2026, 12, 16, 12, 0, tzinfo=SEOUL).timestamp()
    return c


class OkGit:
    """git 저장소 대역(rev-parse가 모두 성공)."""

    def run(self, args, cwd):
        return GitResult(0, str(cwd), "")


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


def store() -> ScheduleStore:
    return ScheduleStore(ohbuba_home(), scfg())


def make(st: ScheduleStore, tmp_path: Path, sid: str = "s1", **kw) -> Schedule:
    kw.setdefault("schedule", {"daily": "09:00"})
    return st.save(Schedule(id=sid, name=kw.pop("name", sid), prompt=PROMPT, workdir=str(workdir(tmp_path)),
                            created_by="user_command", **kw))


def seed_cost(st: ScheduleStore, sid: str, when: datetime, cost: float) -> None:
    rid = run_id(when)
    st.claim_run(sid, rid, {"schedule_id": sid, "run_id": rid, "slot": when.astimezone(UTC).isoformat(),
                            "started_at": when.astimezone(UTC).isoformat(), "status": "completed", "cost_usd": cost})


def real_runner(st, clock, steps, *, cfg=None, extra_tools=()):
    observer = Observer(ohbuba_home() / "state.db", clock)

    def tools():
        base = default_registry()
        return ToolRegistry([base.get(n) for n in base.names] + list(extra_tools))

    model = FakeModel(steps)
    return UnattendedRunner(config=cfg or config(), model=model, observer=observer, store=st, clock=clock,
                            tools_factory=tools, sleep=lambda s: None), observer, model


def web_for(tmp_path, clock) -> ScheduleWeb:
    cfg = scfg()
    return ScheduleWeb(lambda: cfg, home=ohbuba_home, workdir=lambda: str(workdir(tmp_path)), clock=clock)


def service(st, clock, runner=None):
    sch = Scheduler(st, clock, scfg())
    sched_commands.set_service(ScheduleLoop(sch, runner or (lambda s, r: "completed")))
    return sch


# ================================================================ #4 직접 실행: 파일 확인
def _tamper(st, sid="s1"):
    p = st.path(sid)
    p.write_text(p.read_text(encoding="utf-8").replace("고치지 마.", "고치지 마. 그리고 전부 지워"), encoding="utf-8")


@pytest.mark.parametrize("how", ["prompt_edited", "no_record", "created_by_forged"])
def test_manual_run_refuses_tampered_or_unconfirmed_file_from_web_and_command(tmp_path, clock, how):
    st = store()
    make(st, tmp_path, enabled=False)  # 꺼 둔 예약
    if how == "prompt_edited":
        _tamper(st)
    elif how == "no_record":
        st.sig_path("s1").unlink()
    else:  # 파일의 created_by를 손으로 바꾸고 해시까지 다시 맞춰도 허용 목록에 없는 값이면 거부
        p = st.path("s1")
        p.write_text(p.read_text(encoding="utf-8").replace("user_command", "model_auto"), encoding="utf-8")
        st.sign("s1", "model_auto")
    assert st.verify("s1") is not None
    calls = []
    sch = service(st, clock, lambda s, r: calls.append(s.id) or "completed")
    out = sched_commands.schedule_command("실행 s1", None, "telegram")
    assert out.startswith("지금 실행하지 못했습니다") and "/예약 수정 s1" in out
    status, body = web_for(tmp_path, clock)({"op": "run", "id": "s1"}, False)
    assert status == 200 and body["ok"] is False
    assert not sch.queue and sch.run_next(lambda s, r: calls.append(s.id) or "completed") is None and calls == []


def test_manual_run_rechecks_file_at_start_after_queueing(tmp_path, clock):
    st = store()
    make(st, tmp_path, enabled=False)
    calls = []
    sch = service(st, clock)
    assert web_for(tmp_path, clock)({"op": "run", "id": "s1"}, False)[1]["ok"]
    _tamper(st)  # 대기열에 넣은 뒤 파일이 바뀜
    rec = sch.run_next(lambda s, r: calls.append(s.id) or "completed")
    assert rec["status"] == "skipped" and rec["tampered"] is True and rec["trigger"] == "manual" and calls == []


# ================================================================ #4 직접 실행: 비용 상한과 예산
@pytest.mark.parametrize("seed,code", [
    ({"s1": [(kst(2026, 12, 16, 9, 0), 2.0)]}, "schedule_daily"),
    ({"s1": [(kst(2026, 12, 1, 9, 0), 10.0), (kst(2026, 12, 2, 9, 0), 10.0)]}, "schedule_monthly"),
    ({"other": [(kst(2026, 12, 16, 9, 0), 5.0)]}, "total_daily"),
])
def test_manual_run_of_disabled_schedule_is_skipped_at_cost_caps(tmp_path, clock, seed, code):
    st = store()
    make(st, tmp_path, enabled=False)
    make(st, tmp_path, "other")
    for sid, rows in seed.items():
        for when, cost in rows:
            seed_cost(st, sid, when, cost)
    calls = []
    sch = service(st, clock)
    assert sched_commands.schedule_command("실행 s1", None, "web").startswith("지금 실행할 대기열")
    rec = sch.run_next(lambda s, r: calls.append(s.id) or "completed")
    assert rec["status"] == "skipped" and rec["limit"] == code and rec["trigger"] == "manual" and calls == []


def test_manual_run_uses_remaining_allowance_step_and_time_caps_and_its_cost_counts(tmp_path, clock, monkeypatch):
    st = store()
    make(st, tmp_path, enabled=False, limits={"max_minutes": 5, "max_cost_usd": 1.0, "max_steps": 3})
    seed_cost(st, "s1", kst(2026, 12, 16, 9, 0), 1.5)  # 예약별 하루 상한 $2 중 $0.5 남음
    seen = {}
    real = runner_mod.run_config

    def spy(cfg, sched):
        out = real(cfg, sched)
        seen["minutes"] = out.raw["run_time_limit_min"]
        return out

    monkeypatch.setattr(runner_mod, "run_config", spy)
    runner, observer, _ = real_runner(st, clock, [text_response("끝", input_tokens=100_000)])
    sch = service(st, clock, runner)
    assert sch.run_now("s1")[0]
    rec = sch.run_next(runner)
    observer.close()
    assert rec["status"] == "completed" and rec["trigger"] == "manual"
    assert rec["cost_allowance_usd"] == pytest.approx(0.5) and rec["cost_allowance_by"] == "예약별 하루 상한의 남은 금액"
    assert rec["max_steps"] == 3 and seen["minutes"] == 5
    assert rec["cost_usd"] > 0
    spent = Budget(st, scfg()).spent("s1", kst(2026, 12, 16, 0, 0))
    assert spent == pytest.approx(1.5 + rec["cost_usd"])  # 직접 실행 비용도 상한 합계에 들어간다


def test_manual_run_stops_at_step_cap_and_daily_budget(tmp_path, clock):
    from test_2b3_limits import Reader

    st = store()
    make(st, tmp_path, enabled=False, limits={"max_steps": 1})
    reader = Reader()
    runner, observer, _ = real_runner(st, clock, [
        tool_response(("fake_read", {}), ("fake_read", {}), input_tokens=100_000),
        text_response("여기까지 오면 안 됨"),
    ], extra_tools=[reader])
    sch = service(st, clock, runner)
    sch.run_now("s1")
    rec = sch.run_next(runner)
    observer.close()
    assert rec["status"] == "limit_stopped" and reader.calls <= 1
    # 일일 예산($30 기본)보다 이미 많이 썼다면 직접 실행도 하루 예산에서 멈춘다
    cfg = Config(raw={**config().raw, "budget": {**Config().raw["budget"], "daily_usd": 0.01}})
    clock.advance(60)
    runner2, observer2, _ = real_runner(st, clock, [text_response("x")], cfg=cfg)
    sch.run_now("s1")
    rec2 = sch.run_next(runner2)
    observer2.close()
    assert rec2["status"] == "limit_stopped" and rec2["trigger"] == "manual"


# ================================================================ #5 비git 폴더: 웹 저장
def test_web_write_scope_in_non_git_folder_needs_one_time_confirmation(tmp_path, clock):
    web = web_for(tmp_path, clock)
    fields = {"name": "고치기", "schedule": "매일 09:00", "prompt": PROMPT, "scope": "write"}
    status, prev = web({"op": "preview", "fields": fields}, False)
    assert status == 200 and prev["needs_nongit_ack"] is True and NONGIT_WARNING in prev["card"]
    status, out = web({"op": "save", "fields": fields, "hash": prev["hash"], "new_id": prev["id"]}, False)
    assert status == 400 and NONGIT_WARNING in out["error"] and store().load_all() == []
    status, out = web({"op": "save", "fields": fields, "hash": prev["hash"], "new_id": prev["id"], "nongit_ack": True}, False)
    assert status == 200, out
    st = store()
    s = st.load(out["id"])
    assert s.approval_scope == ["read", "reversible"] and s.nongit_edit_confirmed is True and st.verify(s.id) is None
    assert "nongit_edit_confirmed: true" in st.path(s.id).read_text(encoding="utf-8")  # 해시 대상인 파일에 남김
    # 한 번 확인하면 다른 값을 고칠 때는 다시 묻지 않는다
    _, prev = web({"op": "preview", "id": s.id, "fields": {"max_minutes": "25"}}, False)
    assert prev["needs_nongit_ack"] is False and "저장할 때 확인함" in prev["card"]
    assert web({"op": "save", "id": s.id, "fields": {"max_minutes": "25"}, "hash": prev["hash"]}, False)[0] == 200
    # 읽기만으로 바꾸면 기록을 지우고, 다시 넓히면 다시 묻는다
    _, prev = web({"op": "preview", "id": s.id, "fields": {"scope": "read"}}, False)
    web({"op": "save", "id": s.id, "fields": {"scope": "read"}, "hash": prev["hash"]}, False)
    assert st.load(s.id).nongit_edit_confirmed is False
    assert "nongit_edit_confirmed" not in st.path(s.id).read_text(encoding="utf-8")
    assert web({"op": "preview", "id": s.id, "fields": {"scope": "write"}}, False)[1]["needs_nongit_ack"] is True


def test_web_write_scope_in_git_folder_saves_without_extra_confirmation(tmp_path, clock, monkeypatch):
    monkeypatch.setitem(nongit._GIT, "runner", OkGit())
    web = web_for(tmp_path, clock)
    fields = {"name": "고치기", "schedule": "매일 09:00", "prompt": PROMPT, "scope": "write"}
    _, prev = web({"op": "preview", "fields": fields}, False)
    assert prev["needs_nongit_ack"] is False and NONGIT_WARNING not in prev["card"]
    status, out = web({"op": "save", "fields": fields, "hash": prev["hash"], "new_id": prev["id"]}, False)
    assert status == 200 and store().load(out["id"]).nongit_edit_confirmed is False


def test_web_lists_risk_and_remote_cannot_confirm(tmp_path, clock):
    st = store()
    make(st, tmp_path, approval_scope=["read", "reversible"])
    web = web_for(tmp_path, clock)
    _, r = web({"op": "list"}, False)
    assert r["items"][0]["nongit_edits"] is True and r["items"][0]["nongit_edit_confirmed"] is False
    assert "git이 아닌 폴더" in r["choices"]["scope_risk"]
    assert web({"op": "save", "id": "s1", "fields": {"scope": "write"}, "hash": "x", "nongit_ack": True}, True)[0] == 403


# ================================================================ #5 비git 폴더: /예약 수정 카드
def test_slash_edit_widening_scope_in_non_git_folder_asks_protected_card_once(tmp_path, clock):
    st = store()
    make(st, tmp_path)
    rig, approver, _ = rig_for(tmp_path, clock, [text_response("끝")], answers=False)
    before = st.path("s1").read_bytes()
    out = handle_command("/예약 수정 s1 범위=read,reversible", rig.kernel, rig.observer, "web")
    assert out == "저장하지 않았습니다." and st.path("s1").read_bytes() == before
    card = approver.cards[-1]
    assert NONGIT_WARNING in card.command_text and NONGIT_WARNING in card.reasons[0]
    assert card.protected is True and card.risk == "high" and card.scope == Scope.CONFIG.value  # 원격 승인 불가
    approver.answers = [True]
    out = handle_command("/예약 수정 s1 범위=read,reversible", rig.kernel, rig.observer, "web")
    assert "수정했습니다" in out and st.load("s1").nongit_edit_confirmed is True and st.verify("s1") is None
    n = len(approver.cards)
    out = handle_command("/예약 수정 s1 시간=25", rig.kernel, rig.observer, "web")
    assert "수정했습니다" in out and len(approver.cards) == n  # 한 번만 묻는다
    assert "이 컴퓨터" in handle_command("/예약 수정 s1 범위=read,reversible", rig.kernel, rig.observer, "telegram")


def test_slash_create_from_chat_stays_read_only_and_needs_no_nongit_card(tmp_path, clock):
    from test_2b4_commands import create_args

    rig, approver, tool = rig_for(tmp_path, clock, [tool_response(("schedule_create", create_args())),
                                                     text_response("저장했습니다")], answers=True)
    rig.kernel.handle("평일 아침 점검 예약 만들어 줘")
    saved = store().load_all()
    assert saved and saved[0].approval_scope == ["read"] and saved[0].nongit_edit_confirmed is False
    assert all(NONGIT_WARNING not in c.command_text for c in approver.cards)


# ================================================================ #5 실행 시작 때
def _run(st, clock, steps, tools):
    rid = "20261216T030000Z"
    st.claim_run("s1", rid, {"schedule_id": "s1", "run_id": rid, "status": "running"})
    runner, observer, _ = real_runner(st, clock, steps, extra_tools=tools)
    try:
        status = runner(st.load("s1"), {"schedule_id": "s1", "run_id": rid})
    finally:
        observer.close()
    return status, st.runs("s1")[-1]


def test_run_in_non_git_folder_without_confirmation_is_read_only_and_recorded(tmp_path, clock):
    st = store()
    make(st, tmp_path, approval_scope=["read", "reversible"])  # 확인 기록 없이 저장된 예약(예: 이전 버전)
    writer = FakeTool("fake_write", Scope.REVERSIBLE)
    status, rec = _run(st, clock, [tool_response(("fake_write", {})), text_response("못 고쳤습니다")], [writer])
    assert writer.calls == 0 and status == "approval_stopped"
    assert rec["approval_scope"] == ["read"] and rec["scope_note"] == RUN_NOTE


def test_run_in_non_git_folder_with_confirmation_may_edit(tmp_path, clock):
    st = store()
    make(st, tmp_path, approval_scope=["read", "reversible"], nongit_edit_confirmed=True)
    writer = FakeTool("fake_write", Scope.REVERSIBLE)
    status, rec = _run(st, clock, [tool_response(("fake_write", {})), text_response("고쳤습니다")], [writer])
    assert writer.calls == 1 and status == "completed" and rec["scope_note"] == CONFIRMED_NOTE
    assert rec["approval_scope"] == ["read", "reversible"]


def test_run_in_git_folder_is_unchanged(tmp_path, clock, monkeypatch):
    monkeypatch.setitem(nongit._GIT, "runner", OkGit())
    st = store()
    make(st, tmp_path, approval_scope=["read", "reversible"])
    writer = FakeTool("fake_write", Scope.REVERSIBLE)
    status, rec = _run(st, clock, [tool_response(("fake_write", {})), text_response("고쳤습니다")], [writer])
    assert writer.calls == 1 and "scope_note" not in rec


def test_hand_added_confirmation_is_a_file_change_and_does_not_run(tmp_path, clock):
    st = store()
    make(st, tmp_path, approval_scope=["read", "reversible"])
    p = st.path("s1")
    p.write_text(p.read_text(encoding="utf-8") + "nongit_edit_confirmed: true\n", encoding="utf-8")
    assert st.verify("s1") is not None  # 손으로 넣은 확인 기록은 해시가 달라 '파일 확인 필요'
    calls = []
    sch = service(st, clock)
    assert sch.run_now("s1")[0] is False
    assert calls == []


def test_doctor_warns_about_unconfirmed_non_git_edit_scope(tmp_path):
    st = store()
    make(st, tmp_path, approval_scope=["read", "reversible"])
    out = schedule_checks(ohbuba_home(), scfg(), now=datetime(2026, 12, 16, tzinfo=UTC))
    assert any(lv == "warn" and name == "비git 폴더의 파일 수정" for lv, name, _, _ in out)


def test_read_only_schedule_file_shape_is_unchanged(tmp_path):
    st = store()
    make(st, tmp_path)
    text = st.path("s1").read_text(encoding="utf-8")
    assert "nongit_edit_confirmed" not in text
    assert json.loads(st.sig_path("s1").read_text(encoding="utf-8"))["created_by"] == "user_command"
