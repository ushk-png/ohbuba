"""설계서 5단계 (다) 마무리: 부르는 곳이 없던 기능이 커널·스케줄러·웹을 거쳐 실제로 불리는지 확인한다.

승인이 필요한 항목 뒤로 미루기(조회만), 한도로 멈춘 항목 이어하기, 멈춘 예약 이어하기, 이른 제안, 카드 줄이기 제안.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from fakes import FakeClock, Rig, ScriptedApprover, make_rig
from ohbuba.commands import handle_command
from ohbuba.config import DEFAULTS, Config, ohbuba_home
from ohbuba.kernel import multi_item, step5c_hooks
from ohbuba.models.fake import FakeModel, text_response, tool_response
from ohbuba.observe import Observer
from ohbuba.safety import modes
from ohbuba.schedule import commands as sched_commands
from ohbuba.schedule import limits as schedule_limits
from ohbuba.schedule import resume
from ohbuba.schedule.runner import UnattendedRunner
from ohbuba.schedule.scheduler import Scheduler, run_id
from ohbuba.schedule.store import Schedule, ScheduleStore
from ohbuba.schedule.web_api import ScheduleWeb

SEOUL = ZoneInfo("Asia/Seoul")


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(schedule_limits, "computer_zone", lambda now: SEOUL)
    sched_commands.clear_service()
    yield
    sched_commands.clear_service()


# ---------------------------------------------------------------- 커널 시험 도구
def cfg(**over) -> Config:
    c = Config()
    for key, value in over.items():
        c.raw[key] = {**c.raw[key], **value} if isinstance(value, dict) and isinstance(c.raw.get(key), dict) else value
    return c


class Approver(ScriptedApprover):
    def __init__(self, answers=True) -> None:
        super().__init__(answers)
        self.notices: list[str] = []

    def notice(self, text: str, *, delay_sec: float = 0.0, irreversible: bool = False) -> bool:
        self.notices.append(text)
        return True


def rig(tmp_path: Path, steps, config: Config | None = None, approver=None, clock=None) -> Rig:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "keep.txt").write_text("중요\n", encoding="utf-8")
    (ws / "memo.txt").write_text("메모\n", encoding="utf-8")
    return make_rig(tmp_path, steps, config=config, approver=approver or Approver(), workspace_root=ws, clock=clock)


def record(*goals: str):
    return tool_response(("intent_set", {"relation": "새 일", "items": [{"goal": g} for g in goals]}))


TWO = ("오래된 백업 정리", "메모 요약")
REMOVE = ("shell_run", {"command": "rm keep.txt"})
READ = ("files_read", {"path": "memo.txt"})


def results(r: Rig) -> list[str]:
    return [str(m.get("content")) for m in r.session.conversation if m.get("role") == "tool"]


def notes(request) -> str:
    return "\n".join(str(m.get("content")) for m in request.messages if m.get("role") == "user")


def medium(**over) -> Config:
    return cfg(approvals={"mode": "medium_up"}, **over)


# ---------------------------------------------------------------- 1. 승인이 필요한 항목 뒤로 미루기
def test_card_call_is_deferred_until_the_other_item_is_done(tmp_path):
    seen: list[int] = []
    approver = Approver()

    def again(_request):
        seen.append(len(approver.cards))  # 두 번째 삭제를 부를 때까지 카드가 없어야 한다
        return tool_response(REMOVE)

    r = rig(tmp_path, [record(*TWO), tool_response(REMOVE), tool_response(READ), again, text_response("끝")],
            medium(), approver)
    r.kernel.handle("백업 정리와 메모 요약을 해 줘")
    assert step5c_hooks.DEFER_TEXT in results(r)[1] and "메모" in results(r)[2]
    assert seen == [0] and len(approver.cards) == 1 and not (r.workspace_root / "keep.txt").exists()
    assert "뒤로 미룬 일은 실행되지 않았습니다" not in r.sink.responses[-1].text


@pytest.mark.parametrize("message,config,items", [
    ("먼저 백업을 정리하고 그다음 메모를 요약해 줘", medium(), TWO),          # 사용자가 순서를 말했다
    ("백업 정리와 메모 요약을 해 줘", medium(multi_item={"enabled": False}), TWO),  # 끔
    ("백업을 정리해 줘", medium(), TWO[:1]),                                   # 미룰 다른 항목이 없다
])
def test_card_is_shown_at_once_when_it_should_not_be_deferred(tmp_path, message, config, items):
    approver = Approver()
    r = rig(tmp_path, [record(*items), tool_response(REMOVE), text_response("끝")], config, approver)
    r.kernel.handle(message)
    assert len(approver.cards) == 1
    assert not any(step5c_hooks.DEFER_TEXT in t for t in results(r))


def test_deferred_call_never_retried_is_reported_and_not_run(tmp_path):
    approver = Approver()
    r = rig(tmp_path, [record(*TWO), tool_response(REMOVE), text_response("끝")], medium(), approver)
    r.kernel.handle("백업 정리와 메모 요약을 해 줘")
    assert approver.cards == [] and (r.workspace_root / "keep.txt").exists()
    assert "뒤로 미룬 일은 실행되지 않았습니다: shell_run rm keep.txt" in r.sink.responses[-1].text


def test_deferral_is_bounded_when_the_call_keeps_changing(tmp_path):
    approver = Approver()
    r = rig(tmp_path, [record(*TWO), tool_response(REMOVE), tool_response(("shell_run", {"command": "rm -f keep.txt"})),
                       text_response("끝")], medium(), approver)
    r.kernel.handle("백업 정리와 메모 요약을 해 줘")
    assert len(approver.cards) == 1  # 항목 2개면 한 번만 미룬다


def _state(r: Rig) -> dict:
    gate = r.kernel._gate
    log = gate._approval_log
    rs = gate._rs()
    return {
        "audit": [(row["kind"], row["tool"], row["detail"]) for row in r.audit.rows()],
        "approval_log": log.rows(cardless=True) if log is not None else None,
        "ledger": [e.key for e in gate._decision.allow_ledger._entries],
        "rules": [(x.id, x.last_used) for x in gate._rules.all()] if gate._rules is not None else None,
        "counters": (gate._run_deletes, len(gate._run_outside), rs.secret_read, rs.outside_seen, list(gate._notes)),
    }


def test_query_changes_nothing_and_predicts_only_real_cards(tmp_path):
    approver = Approver()
    r = rig(tmp_path, [], medium(), approver)
    gate, env, tools = r.kernel._gate, r.kernel._env, r.kernel._tools
    before = _state(r)
    remove = tools.get("shell_run")
    assert gate.would_card(remove, {"command": "rm keep.txt"}, env) is True
    assert gate.would_card(tools.get("files_read"), {"path": "memo.txt"}, env) is False
    assert gate.would_card(tools.get("files_delete"), {"path": "keep.txt"}, env) is False  # 휴지통: 카드 없음
    assert gate.would_card(remove, {"command": "ls"}, env) is False
    assert _state(r) == before and approver.cards == []
    # 조회가 True여도 실제 검토는 그대로 카드를 띄운다(조회는 아무것도 허용하지 않는다)
    verdict = gate.review(remove, {"command": "rm keep.txt"}, env, run_id=None, user_texts=[])
    assert verdict.carded and len(approver.cards) == 1


@pytest.mark.parametrize("mode", [modes.HIGH_ONLY, modes.AUTO])
def test_query_is_false_where_the_mode_shows_no_card(tmp_path, mode):
    r = rig(tmp_path, [], cfg(), Approver())
    r.kernel._gate._mode = lambda: mode
    assert r.kernel._gate.would_card(r.kernel._tools.get("shell_run"), {"command": "rm keep.txt"}, r.kernel._env) is False


def test_query_follows_tools_that_always_ask_except_in_auto_mode(tmp_path):
    r = rig(tmp_path, [], cfg(), Approver())
    gate, env = r.kernel._gate, r.kernel._env
    base = r.kernel._tools.get("files_read")
    always = SimpleNamespace(name="always_asks", action_class=base.action_class, approval_scope=base.approval_scope,
                             force_card=lambda args, env: True)
    assert gate.would_card(always, {}, env) is True
    gate._mode = lambda: modes.AUTO
    assert gate.would_card(always, {}, env) is False


def test_audit_and_cards_match_with_the_feature_off(tmp_path):
    """순서를 말해 미루지 않는 실행에서, 조회가 끼어도 카드 수와 승인·감사 기록이 끈 것과 같다."""
    got = []
    for name, enabled in (("on", True), ("off", False)):
        approver = Approver()
        r = rig(tmp_path / name, [record(*TWO), tool_response(REMOVE), text_response("끝")],
                medium(multi_item={"enabled": enabled}), approver)
        r.kernel.handle("먼저 백업을 정리하고 그다음 메모를 요약해 줘")
        rows = [(row["kind"], row["tool"]) for row in r.audit.rows() if row["run_id"] == r.kernel.last_run_id]
        got.append((len(approver.cards), rows))
    assert got[0] == got[1]


@pytest.mark.parametrize("text,expected", [
    ("먼저 A를 하고 B를 해", True), ("A 한 다음에 B", True), ("do A, then B", True),
    ("A와 B를 해 줘", False), ("로그인을 고치고 노트 앱도 비교해 줘", False),
])
def test_states_order(text, expected):
    assert multi_item.states_order(text) is expected


# ---------------------------------------------------------------- 3·4. 이른 제안과 카드 줄이기 제안
def test_many_items_suggestion_appears_before_the_run_ends_and_only_once(tmp_path):
    approver = Approver()
    at_second_call: list[list[str]] = []

    def later(_request):
        at_second_call.append(list(approver.notices))
        return tool_response(READ)

    goals = [f"할 일 {n}" for n in range(1, 7)]
    r = rig(tmp_path, [record(*goals), later, text_response("끝"), text_response("또 끝")], cfg(), approver)
    r.kernel.handle("여섯 가지를 해 줘")
    r.kernel.handle("이어서 해 줘")
    many = [n for n in approver.notices if "할 일이 6개" in n]
    assert len(many) == 1 and any("할 일이 6개" in n for n in at_second_call[0])
    assert "할 일이 6개" not in r.sink.responses[0].text


def test_no_suggestion_when_off(tmp_path):
    approver = Approver()
    r = rig(tmp_path, [record(*[f"할 일 {n}" for n in range(1, 7)]), text_response("끝")],
            cfg(multi_item={"enabled": False}), approver)
    r.kernel.handle("여섯 가지를 해 줘")
    assert not any("할 일이" in n for n in approver.notices) and "할 일이" not in r.sink.responses[-1].text


def test_card_reduce_suggestion_reads_the_real_log_once_per_conversation(tmp_path):
    approver = Approver()
    steps = [tool_response(("shell_run", {"command": f"rm f{n}.txt"})) for n in range(5)]
    r = rig(tmp_path, [*steps, text_response("하나"), text_response("둘"), text_response("셋")], medium(), approver)
    log = r.kernel._gate._approval_log
    for _ in range(5):  # 읽기·중위험 카드를 같은 모양으로 늘 허용한 기록
        log.write(tool="shell_run", target="make check", tier="중위험", source="", result="허용", channel="local")
    r.kernel.handle("정리해 줘")
    r.kernel.handle("또 해 줘")
    assert ["카드 줄이기" in x.text for x in r.sink.responses] == [True, False]
    r.kernel.new_conversation()
    r.kernel.handle("새 대화 안녕")
    assert "카드 줄이기" in r.sink.responses[-1].text


def test_no_card_reduce_suggestion_without_repeats(tmp_path):
    r = rig(tmp_path, [text_response("하나")])
    r.kernel.handle("안녕")
    assert "카드 줄이기" not in r.sink.responses[-1].text


# ---------------------------------------------------------------- 2. 한도로 멈춘 항목 이어하기
def limit_cfg(level: int = 1, **over) -> Config:
    c = medium(**over)
    c.raw["run_time_limit_min"] = 5
    c.raw["limits"]["grace"]["level_interactive"] = level
    c.raw["limits"]["time_extension_mode"] = "review"
    return c


def slow(clock, call, minutes=6):
    def step(_request):
        clock.advance(minutes * 60)
        return tool_response(call)
    return step


def stop_review():
    return text_response(json.dumps({"verdict": "stop", "remaining_work": "메모 요약", "remaining_steps_estimate": 1,
                                     "extra_minutes": 0, "extra_cost_usd": 0, "evidence": []}, ensure_ascii=False))


def paused_rig(tmp_path, after, *, level=1):
    """항목 2개 중 삭제를 거절당한 뒤 시간 한도에 닿아 멈춘 대화. level 0은 `/계속` 대상이 아닌 끝(time_limit)이다."""
    clock = FakeClock()
    approver = Approver(False)
    reviews = [stop_review()] if level else []
    r = rig(tmp_path, [record(*TWO), tool_response(REMOVE), slow(clock, READ), *reviews, *after],
            limit_cfg(level), approver, clock)
    r.kernel.handle("먼저 백업을 정리하고 그다음 메모를 요약해 줘")
    assert r.sink.responses[-1].outcome == ("paused" if level else "time_limit") and len(approver.cards) == 1
    return r, approver


@pytest.mark.parametrize("level,restarted", [(1, False), (1, True), (0, False)])
def test_continue_reads_saved_items_and_does_not_retry_the_denied_action(tmp_path, legacy_limits, level, restarted):
    r, approver = paused_rig(tmp_path, [tool_response(REMOVE), text_response("이어서 끝")], level=level)
    assert "남은 항목(2개)을 저장했습니다" in r.sink.responses[-1].text
    if restarted:  # 다시 켠 뒤: 메모리의 멈춘 작업과 거절 목록이 없다
        r.kernel._paused = None
        r.kernel._active_context().step5c_denied = ()
    assert r.kernel.resume_command() == "/계속"
    assert handle_command("/계속", r.kernel, r.observer) == ""
    assert r.sink.responses[-1].text.startswith("이어서 끝")
    assert "[어부바 이어하기]" in notes(r.model.requests[-2]) and "메모 요약" in notes(r.model.requests[-2])
    assert len(approver.cards) == 1 and (r.workspace_root / "keep.txt").exists()  # 똑같은 명령도 카드를 다시 띄우지 않는다
    assert any("거절한 행동" in t for t in results(r))
    assert handle_command("/계속", r.kernel, r.observer) == "이어 갈 한도 중단 작업이 없습니다."


def test_new_request_closes_the_saved_items(tmp_path, legacy_limits):
    r, _ = paused_rig(tmp_path, [text_response("다른 일 끝")])
    r.kernel.handle("다른 일을 해 줘")
    assert r.kernel.resume_command() is None
    assert handle_command("/계속", r.kernel, r.observer) == "이어 갈 한도 중단 작업이 없습니다."


def test_nothing_is_saved_or_offered_when_off(tmp_path):
    clock = FakeClock()
    r = rig(tmp_path, [record(*TWO), slow(clock, READ)], limit_cfg(0, multi_item={"enabled": False}), Approver(), clock)
    r.kernel.handle("백업 정리와 메모 요약을 해 줘")
    assert "저장했습니다. `/계속`" not in r.sink.responses[-1].text
    r.kernel._paused = None
    assert r.kernel.resume_command() is None


# ---------------------------------------------------------------- 2. 멈춘 예약 이어하기
def scfg(**over) -> dict:
    return {"schedule": dict(DEFAULTS["schedule"], enabled=True), **over}


def schedule_setup(tmp_path, clock, model_steps=(), *, config_over=None, sched_over=None):
    clock.t = datetime(2026, 12, 16, 15, 0, tzinfo=SEOUL).timestamp()
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "memo.txt").write_text("메모\n", encoding="utf-8")
    raw = scfg(**(config_over or {}))
    store = ScheduleStore(ohbuba_home(), raw)
    fields = {"id": "s1", "name": "점검", "schedule": {"daily": "09:00"}, "prompt": "상태를 정리해줘.",
              "workdir": str(ws), "created_by": "user_command", "approval_scope": ["read"],
              "limits": {"max_cost_usd": 1.0, "max_minutes": 10, "max_steps": 10}, **(sched_over or {})}
    store.save(Schedule(**fields))
    scheduler = Scheduler(store, clock, raw)
    model = FakeModel(list(model_steps))
    runner = UnattendedRunner(config=Config(raw={**Config().raw, **raw}), model=model,
                              observer=Observer(ohbuba_home() / "state.db", clock), store=store, clock=clock,
                              sleep=lambda s: None)
    sched_commands.set_service(SimpleNamespace(scheduler=scheduler))
    return store, scheduler, runner, model


def stopped(store, when: datetime, status="limit_stopped", **extra) -> str:
    rid = run_id(when)
    store.claim_run("s1", rid, {"schedule_id": "s1", "run_id": rid, "slot": "2026-12-16T00:00:00+00:00",
                                "started_at": "2026-12-16T00:00:00+00:00", "status": status, "cost_usd": 0.4,
                                "cost_allowance_usd": 1.0, "approval_scope": ["read"], "result": "절반 함", **extra})
    return rid


WHEN = datetime(2026, 12, 16, 9, 0, tzinfo=SEOUL)


def test_resume_runs_through_the_queue_with_remaining_budget_and_same_scope(tmp_path, clock):
    store, scheduler, runner, model = schedule_setup(tmp_path, clock, [text_response("이어서 끝")])
    parent = stopped(store, WHEN)
    ok, text = scheduler.resume_stopped("s1")
    assert ok and "$0.6" in text
    assert scheduler.resume_stopped("s1") == (False, "같은 예약이 이미 실행 중이거나 대기 중입니다")  # 겹쳐 잇지 않는다
    rec = scheduler.run_next(runner)
    assert rec["status"] == "completed" and rec["resumed_from"] == parent
    assert rec["cost_allowance_usd"] == pytest.approx(0.6) and rec["approval_scope"] == ["read"]
    assert runner.last_approver.allowed == frozenset({"read"})
    assert runner.last_approver.max_cost_usd == runner.last_approver.max_cost_ceiling_usd == pytest.approx(0.6)
    assert "절반 함" in notes(model.requests[0])
    assert scheduler.resume_stopped("s1") == (False, "이어 갈 멈춘 실행이 없습니다")


def test_resume_never_grows_budget_past_caps(tmp_path, clock):
    store, scheduler, runner, _ = schedule_setup(tmp_path, clock, [text_response("끝")])
    stopped(store, WHEN)  # 오늘 $0.4를 썼다. 예약별 하루 상한 $2
    assert scheduler.resume_stopped("s1", extra_usd=50)[0]
    assert scheduler.run_next(runner)["cost_allowance_usd"] == pytest.approx(1.6)


def test_denied_action_of_a_stopped_schedule_is_not_retried(tmp_path, clock):
    write = tool_response(("files_edit", {"path": "memo.txt", "start_line": 1, "end_line": 1, "old_text": "메모",
                                          "new_text": "바꿈"}))
    store, scheduler, runner, model = schedule_setup(
        tmp_path, clock, [write, text_response("멈춤"), write, text_response("못 바꿈")])
    assert scheduler.run_now("s1")[0]
    first = scheduler.run_next(runner)
    assert first["status"] == "approval_stopped" and first["denied_actions"][0]["tool"] == "files_edit"
    clock.advance(60)
    assert scheduler.resume_stopped("s1")[0]
    scheduler.run_next(runner)
    assert "거절한 행동" in "\n".join(str(m.get("content")) for m in model.requests[-1].messages)


@pytest.mark.parametrize("status,extra,why", [
    ("completed", {}, "이어 갈 멈춘 실행이 없습니다"),
    ("interrupted", {}, "이어 갈 멈춘 실행이 없습니다"),
    ("limit_stopped", {"cost_usd": 1.0}, "남은 금액이 없습니다"),
    ("limit_stopped", {"cost_allowance_usd": None}, "남은 금액이 없습니다"),
])
def test_resume_is_refused(tmp_path, clock, status, extra, why):
    store, scheduler, _, _ = schedule_setup(tmp_path, clock)
    stopped(store, WHEN, status, **extra)
    ok, text = scheduler.resume_stopped("s1")
    assert not ok and why in text and not scheduler.queue


def test_resume_is_off_with_multi_item(tmp_path, clock):
    store, scheduler, _, _ = schedule_setup(tmp_path, clock, config_over={"multi_item": {"enabled": False}})
    stopped(store, WHEN)
    ok, text = scheduler.resume_stopped("s1")
    assert not ok and "multi_item.enabled" in text


def test_resume_command_rules_for_remote_model_and_words(tmp_path, clock):
    store, scheduler, _, _ = schedule_setup(tmp_path, clock)
    stopped(store, WHEN)
    kernel = rig(tmp_path / "k", []).kernel
    obs = kernel._observer
    assert "이 컴퓨터에서만" in handle_command("/예약 이어하기 s1 추가=1", kernel, obs, "telegram")
    assert "사용자만" in handle_command("/예약 이어하기 s1", kernel, obs, "web", by_model=True)
    assert "0 이상의 숫자" in handle_command("/예약 이어하기 s1 추가=-1", kernel, obs, "web")
    assert "사용법" in handle_command("/예약 이어하기 s1 뭐", kernel, obs, "web")
    assert not scheduler.queue
    assert "대기열에 넣었습니다" in handle_command("/예약 이어하기 s1 새로", kernel, obs, "telegram")
    assert store.runs("s1")[-1]["resume_data_mode"] == "refresh"


def test_model_has_no_way_to_call_resume():
    from ohbuba import command_registry

    assert not any("이어하기" in line for line in command_registry.slash_heads())
    assert not any("이어하기" in c.name for c in command_registry.COMMANDS)


def test_web_history_offers_resume_and_remote_cannot_add_money(tmp_path, clock):
    store, scheduler, _, _ = schedule_setup(tmp_path, clock)
    stopped(store, WHEN)
    web = ScheduleWeb(lambda: scfg(), home=ohbuba_home, clock=clock)
    assert web({"op": "history", "id": "s1"}, False)[1]["resumable"]["remaining_usd"] == pytest.approx(0.6)
    assert web({"op": "history", "id": "s1"}, True)[1]["resumable"]["can_add"] is False
    code, body = web({"op": "continue", "id": "s1", "extra_usd": "1"}, True)
    assert code == 200 and not body["ok"] and not scheduler.queue
    code, body = web({"op": "continue", "id": "s1", "data_mode": "refresh"}, True)
    assert code == 200 and body["ok"] and len(scheduler.queue) == 1
    assert "resumable" not in web({"op": "history", "id": "s1"}, False)[1]


def test_resume_over_http_remote_without_money_only(tmp_path, clock, monkeypatch):
    from ohbuba.gateway.web import server as srv
    from test_web import Rig as WebRig

    store, scheduler, _, _ = schedule_setup(tmp_path, clock)
    stopped(store, WHEN)
    web = WebRig(clock=clock)
    try:
        web.adapter.schedule_fn = ScheduleWeb(lambda: scfg(), home=ohbuba_home, clock=clock)
        web.login()
        monkeypatch.setattr(srv, "is_loopback", lambda addr: False)  # 같은 와이파이의 다른 기기
        csrf = json.loads(web.req("GET", "/api/schedules")[1])["csrf"]

        def post(**body):
            resp, raw = web.req("POST", "/api/schedules", {"op": "continue", "id": "s1", "csrf": csrf, **body})
            return resp.status, json.loads(raw)

        assert post(extra_usd="2")[1]["ok"] is False and not scheduler.queue
        assert post()[1]["ok"] is True and len(scheduler.queue) == 1
    finally:
        web.close()


def test_remote_web_chat_cannot_add_money(tmp_path, clock):
    store, scheduler, _, _ = schedule_setup(tmp_path, clock)
    stopped(store, WHEN)
    kernel = rig(tmp_path / "k", []).kernel
    out = handle_command("/예약 이어하기 s1 추가=1", kernel, kernel._observer, "web", "web-remote")
    assert "이 컴퓨터에서만" in out and not scheduler.queue


def test_stopped_run_picks_only_the_latest_started_run():
    def rec(rid, status, started=True):
        return {"run_id": rid, "status": status, **({"started_at": "x"} if started else {})}

    assert resume.stopped_run([rec("1", "limit_stopped"), rec("2", "skipped", False)])["run_id"] == "1"
    assert resume.stopped_run([rec("1", "limit_stopped"), rec("2", "completed")]) is None
    assert resume.stopped_run([rec("1", "limit_stopped"), rec("2", "queued", False)]) is None
    assert resume.stopped_run([rec("1", "paused", False)]) is None


def test_json_round_trip_of_denials_is_stable():
    denied = multi_item.DeniedActions()
    entry = denied.record("shell_run", {"command": "rm keep.txt"})
    data = json.loads(json.dumps(step5c_hooks._plain(entry)))
    carried = multi_item.DeniedActions()
    carried.carry(step5c_hooks._from_plain([data]))
    assert carried.match("shell_run", {"command": "rm keep.txt"}) is not None
    assert denied.match("shell_run", {"command": "rm keep.txt"}) is None  # 같은 실행 안에서는 카드가 다시 뜬다
