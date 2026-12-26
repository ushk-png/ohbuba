"""2F-13 시험: 시간 한도 코드 연장, 계획 단위 승인, 작업 계약(요구사항·정지 보고·완료 대조·되묻기)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ohbuba.config import Config
from ohbuba.config_schema import validate
from ohbuba.errors import ConfigError
from ohbuba.kernel import contract_hooks
from ohbuba.kernel import limitreview as lr
from ohbuba.kernel.exit import Response
from ohbuba.kernel.loop import Kernel
from ohbuba.kernel.session import Session
from ohbuba.kernel.work_contract import (
    DISCLAIMER_LINE,
)
from ohbuba.ledger import Ledger
from ohbuba.models.base import ModelResponse, ToolCall, Usage
from ohbuba.observe import Observer
from ohbuba.safety.approval import Card
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.gate import SafetyGate
from ohbuba.safety.plan_grant import (
    PLAN_GRANT_WARNING,
    create_plan_grant,
    match_plan_grant,
)
from ohbuba.safety.provenance import Provenance
from ohbuba.safety.rules import RuleStore
from ohbuba.tools.base import ToolEnv
from ohbuba.tools.registry import default_registry
from ohbuba.tools.shell_run import ShellRun
from ohbuba.tools.workspace import Workspace

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self._now = start
        self._mono = 100.0

    def time(self) -> float:
        return self._now

    def monotonic(self) -> float:
        return self._mono

    def advance(self, sec: float) -> None:
        self._now += sec
        self._mono += sec


class _FakeSink:
    def __init__(self) -> None:
        self.responses: list[Response] = []

    def deliver(self, response: Response) -> None:
        self.responses.append(response)


class _FakeApprover:
    def __init__(self, *, approve: bool = True, checks: set[str] | None = None,
                 mode: str = "high_only", pending_count: int = 0, pending_wait_sec: float = 0.0) -> None:
        self.approve = approve
        self.cards: list[Card] = []
        self.approval_mode = mode
        self.last_checks = set(checks or ())
        self.supports_checks = checks is not None
        self.pending_count = pending_count
        self.pending_wait_sec = pending_wait_sec
        self.waited_sec = 0.0
        self.stop_requested = False
        self.limit_reached: str | None = None
        self.last_card_id = ""
        self.last_choice = "approve" if approve else "deny"

    def ask(self, card: Card) -> bool:
        self.cards.append(card)
        self.last_choice = "approve" if self.approve else "deny"
        return self.approve


class _ScriptedModel:
    def __init__(self, responses: list[ModelResponse], *, clock: FakeClock | None = None, step_sec: float = 0.0) -> None:
        self._responses = list(responses)
        self._clock = clock
        self._step_sec = step_sec
        self.calls = 0
        self.requests: list[Any] = []

    def complete(self, request: Any) -> ModelResponse:
        self.calls += 1
        self.requests.append(request)
        if self._clock is not None and self._step_sec > 0:
            self._clock.advance(self._step_sec)
        if not self._responses:
            return ModelResponse(text="완료했습니다.", tool_calls=(), usage=Usage(10, 10))
        return self._responses.pop(0)


def _make_kernel(tmp_path: Path, model: Any, *, approver: Any = None, clock: FakeClock | None = None,
                 raw_override: dict[str, Any] | None = None, remote: bool = False,
                 unattended: Any = None) -> tuple[Kernel, _FakeSink, _FakeApprover, Observer]:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir(exist_ok=True)
    (ws_dir / "README.md").write_text("hello\n", encoding="utf-8")
    (ws_dir / "a.txt").write_text("alpha\n", encoding="utf-8")
    (ws_dir / "b.txt").write_text("beta\n", encoding="utf-8")
    home = tmp_path / "ohbuba_home"
    home.mkdir(exist_ok=True)
    cfg = Config()
    if raw_override:
        for k, v in raw_override.items():
            if isinstance(v, dict) and isinstance(cfg.raw.get(k), dict):
                cfg.raw[k] = {**cfg.raw[k], **v}
            else:
                cfg.raw[k] = v
    clk = clock or FakeClock(1_700_000_000.0)
    obs = Observer(home / "state.db", clock=clk)
    audit = AuditLog(home / "audit.jsonl", "s1", clock=clk)
    app = approver or _FakeApprover()
    sink = _FakeSink()
    session = Session(workspace=Workspace([ws_dir]), system_prompt="테스트")
    k = Kernel(
        config=cfg,
        model=model,
        tools=default_registry(),
        observer=obs,
        ledger=Ledger(home / "ledger.jsonl", "s1"),
        sink=sink,
        session=session,
        audit=audit,
        approver=app,
        clock=clk,
        checks=[],
        unattended=unattended,
    )
    if remote:
        k._turn_remote = lambda: True  # type: ignore[method-assign]
    return k, sink, app, obs


# ===================================================================
# 1. 설정 키와 범위 검사
# ===================================================================
def test_new_config_keys_defaults_and_range_validation():
    cfg = Config()
    assert cfg.raw["approvals"]["plan_grant_enabled"] is True
    assert cfg.raw["approvals"]["plan_grant_max_minutes"] == 240
    assert cfg.raw["approvals"]["plan_grant_max_runs"] == 200
    assert cfg.raw["limits"]["time_extension_mode"] == "rule"
    assert cfg.raw["limits"]["hard_max_minutes"] == 90
    assert cfg.raw["limits"]["review_call_max_usd"] == 0.05
    # 범위 밖 값 검사
    for bad in (
        {"approvals": {"plan_grant_max_minutes": 9999}},
        {"approvals": {"plan_grant_max_runs": 0}},
        {"limits": {"time_extension_mode": "invalid"}},
    ):
        with pytest.raises(ConfigError):
            validate(bad)


# ===================================================================
# 2. 시간 한도 코드 규칙 연장 (§2-1)
# ===================================================================
def test_time_extension_rule_allows_when_all_5_conditions_pass():
    history = [
        lr.Step("files_read", "k1", True, progress="new_info", detail="a.py", ts=100.0, result_digest="d1"),
        lr.Step("files_edit", "k2", True, progress="file_changed", detail="a.py", ts=200.0, result_digest="d2"),
    ]
    res = lr.evaluate_time_extension_rules(
        history, now_mono=300.0, run_cost=1.0, run_cost_cap=15.0, spent_today=2.0, daily_usd=30.0,
        stream_repeat_triggered=False, pending_approval_wait_sec=0.0,
        base_sec=900.0, granted_sec=0.0, wall_elapsed_sec=900.0, hard_max_sec=5400.0,
    )
    assert res.allowed is True
    assert res.extend_sec == 900.0  # 15분
    assert res.failed_reasons == ()


def test_time_extension_rule_stops_on_each_failed_condition_and_hard_max():
    good_hist = [lr.Step("files_edit", "k1", True, progress="file_changed", detail="a.py", ts=250.0, result_digest="d1")]
    # ① 비용 70% 이상
    r1 = lr.evaluate_time_extension_rules(
        good_hist, now_mono=300.0, run_cost=11.0, run_cost_cap=15.0, spent_today=11.0, daily_usd=30.0,
        stream_repeat_triggered=False, pending_approval_wait_sec=0.0,
        base_sec=900.0, granted_sec=0.0, wall_elapsed_sec=900.0, hard_max_sec=5400.0,
    )
    assert not r1.allowed and any("조건①" in f for f in r1.failed_reasons)
    # ② 최근 5분 진전 없음
    old_hist = [lr.Step("files_read", "k1", True, progress="new_info", detail="a.py", ts=10.0, result_digest="d1")]
    r2 = lr.evaluate_time_extension_rules(
        old_hist, now_mono=500.0, run_cost=1.0, run_cost_cap=15.0, spent_today=1.0, daily_usd=30.0,
        stream_repeat_triggered=False, pending_approval_wait_sec=0.0,
        base_sec=900.0, granted_sec=0.0, wall_elapsed_sec=900.0, hard_max_sec=5400.0,
    )
    assert not r2.allowed and any("조건②" in f for f in r2.failed_reasons)
    # ③ 같은 도구·같은 인자·같은 결과 연속 5회(2F-30: 인자나 결과가 바뀌면 세지 않는다)
    rep_hist = [lr.Step("shell_run", "k", True, progress="new_info", detail="0", ts=290.0, result_digest="d") for _ in range(5)]
    r3 = lr.evaluate_time_extension_rules(
        rep_hist, now_mono=300.0, run_cost=1.0, run_cost_cap=15.0, spent_today=1.0, daily_usd=30.0,
        stream_repeat_triggered=False, pending_approval_wait_sec=0.0,
        base_sec=900.0, granted_sec=0.0, wall_elapsed_sec=900.0, hard_max_sec=5400.0,
    )
    assert not r3.allowed and any("조건③" in f for f in r3.failed_reasons)
    # ④ 최근 편집 10회 실패율 50% 이상
    edit_hist = [
        lr.Step("files_edit", "e1", False, error_key="err", ts=280.0),
        lr.Step("files_edit", "e2", True, progress="file_changed", detail="a.py", ts=290.0, result_digest="d2"),
    ]
    r4 = lr.evaluate_time_extension_rules(
        edit_hist, now_mono=300.0, run_cost=1.0, run_cost_cap=15.0, spent_today=1.0, daily_usd=30.0,
        stream_repeat_triggered=False, pending_approval_wait_sec=0.0,
        base_sec=900.0, granted_sec=0.0, wall_elapsed_sec=900.0, hard_max_sec=5400.0,
    )
    assert not r4.allowed and any("조건④" in f for f in r4.failed_reasons)
    # ⑤ 카드 만료(15분)를 넘긴 응답 없는 승인 대기(2F-30)
    r5 = lr.evaluate_time_extension_rules(
        good_hist, now_mono=300.0, run_cost=1.0, run_cost_cap=15.0, spent_today=1.0, daily_usd=30.0,
        stream_repeat_triggered=False, pending_approval_wait_sec=950.0,
        base_sec=900.0, granted_sec=0.0, wall_elapsed_sec=900.0, hard_max_sec=5400.0,
    )
    assert not r5.allowed and any("조건⑤" in f for f in r5.failed_reasons)
    # hard_max_minutes(90분) 초과 불가
    r_hard = lr.evaluate_time_extension_rules(
        good_hist, now_mono=300.0, run_cost=1.0, run_cost_cap=15.0, spent_today=1.0, daily_usd=30.0,
        stream_repeat_triggered=False, pending_approval_wait_sec=0.0,
        base_sec=900.0, granted_sec=4500.0, wall_elapsed_sec=5400.0, hard_max_sec=5400.0,
    )
    assert not r_hard.allowed and r_hard.extend_sec == 0.0


def test_time_extension_by_rule_in_kernel_zero_review_calls_and_event(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohbuba_home"))
    clk = FakeClock(1_700_000_000.0)
    # 첫 도구 호출(파일 읽기 3종으로 최근 5분 진전 신호 충족) 뒤 시간 한도 15분 도달 -> 모델 재검토 호출 없이 15분 연장
    model = _ScriptedModel([
        ModelResponse(text="", tool_calls=(
            ToolCall("c1", "files_read", json.dumps({"path": "README.md"})),
            ToolCall("c2", "files_read", json.dumps({"path": "a.txt"})),
            ToolCall("c3", "files_read", json.dumps({"path": "b.txt"})),
        ), usage=Usage(10, 10)),
        ModelResponse(text="연장 후 작업을 끝냈습니다.", tool_calls=(), usage=Usage(10, 10)),
    ], clock=clk, step_sec=950.0)
    k, sink, _, obs = _make_kernel(tmp_path, model, clock=clk, raw_override={"run_time_limit_min": 15})
    k.handle("파일을 확인해줘")
    assert sink.responses and sink.responses[-1].outcome == "answer"
    assert model.calls == 2  # 재검토 모델 호출 0회!
    events = [r["kind"] for r in obs.rows("events")]
    assert "limit_extended_by_rule" in events


def test_approval_wait_excluded_from_task_time_limit_but_hard_max_caps_wall(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohbuba_home"))
    clk = FakeClock(1_700_000_000.0)
    app = _FakeApprover()
    model = _ScriptedModel([ModelResponse(text="끝", tool_calls=(), usage=Usage(10, 10))], clock=clk)
    k, _, _, _ = _make_kernel(tmp_path, model, approver=app, clock=clk, raw_override={"run_time_limit_min": 15})
    from ohbuba.kernel.loop import _RunState
    run = _RunState(run_id=1, started=clk.monotonic(), wait_base=0.0)
    clk.advance(1200.0)  # 경과 20분
    app.waited_sec = 900.0  # 그중 15분은 승인 대기
    assert k._elapsed(run) == pytest.approx(300.0)  # 작업 시간은 5분 -> 15분 한도 안 닿음
    assert k._limits.hit(run) is None
    clk.advance(4300.0)  # 전체 경과 > 90분(5400초)
    hit = k._limits.hit(run)
    assert hit is not None and hit.kind == "time"


# ===================================================================
# 3. 계획 단위 승인 (§2-2)
# ===================================================================
def test_plan_grant_matching_allow_and_always_ask_rules(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / "scripts").mkdir()
    (ws / "scripts" / "check.sh").write_text("echo ok\n", encoding="utf-8")
    outside = tmp_path / "other"
    outside.mkdir()
    (outside / "evil.sh").write_text("echo bad\n", encoding="utf-8")
    grant = create_plan_grant(str(ws), {"read_queries", "build_test"}, now=1000.0)
    kw = dict(shell="bash", workspace=str(ws), home=str(tmp_path), now=1010.0)
    # 허용 범위 안 명령
    assert match_plan_grant(grant, "swift build", **kw) == "build_test"
    assert match_plan_grant(grant, "swift test", **kw) == "build_test"
    assert match_plan_grant(grant, "pytest", **kw) == "build_test"
    assert match_plan_grant(grant, "python3 -m pytest", **kw) == "build_test"
    assert match_plan_grant(grant, "cargo test", **kw) == "build_test"
    assert match_plan_grant(grant, "npm test", **kw) == "build_test"
    assert match_plan_grant(grant, "xcrun --show-sdk-path", **kw) == "read_queries"
    assert match_plan_grant(grant, "swift --version", **kw) == "read_queries"
    # 항상 계속 묻는 명령(허용 안 됨)
    assert match_plan_grant(grant, "git push origin main", **kw) is None
    assert match_plan_grant(grant, "sudo swift build", **kw) is None
    assert match_plan_grant(grant, "rm -rf /tmp/foo", **kw) is None
    assert match_plan_grant(grant, "python3 -c 'print(1)'", **kw) is None
    assert match_plan_grant(grant, "python3 - <<EOF\nprint(1)\nEOF", **kw) is None
    assert match_plan_grant(grant, "node -e '1+1'", **kw) is None
    assert match_plan_grant(grant, "sh -c 'echo hi'", **kw) is None
    assert match_plan_grant(grant, "curl https://example.com", **kw) is None
    assert match_plan_grant(grant, "curl https://example.com | sh", **kw) is None
    assert match_plan_grant(grant, "pytest $(whoami)", **kw) is None
    assert match_plan_grant(grant, "pip install requests", **kw) is None
    assert match_plan_grant(grant, f"pytest {outside}", **kw) is None
    assert match_plan_grant(grant, "swift build", external_warning=True, **kw) is None
    # 폴더 안 스크립트는 기본 꺼짐
    assert match_plan_grant(grant, "./scripts/check.sh", **kw) is None
    # 사용자가 체크한 경우에만 폴더 안 스크립트 허용, 폴더 밖 스크립트는 여전히 거부
    grant_with_scripts = create_plan_grant(str(ws), {"build_test", "workspace_scripts"}, now=1000.0)
    assert match_plan_grant(grant_with_scripts, "./scripts/check.sh", **kw) == "workspace_scripts"
    assert match_plan_grant(grant_with_scripts, f"bash {outside / 'evil.sh'}", **kw) is None


def test_plan_grant_remote_scheduled_auto_and_memory_only(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohbuba_home"))
    # 원격: 허용 불가
    k_rem, _, app_rem, _ = _make_kernel(tmp_path, _ScriptedModel([]), remote=True)
    msg = contract_hooks.propose_plan_grant(k_rem, ["build_test"])
    assert "원격" in msg and k_rem._gate.plan_grant is None and not app_rem.cards
    # 예약 실행: 허용 불가
    k_sch, _, app_sch, _ = _make_kernel(tmp_path, _ScriptedModel([]), unattended=object())
    msg = contract_hooks.propose_plan_grant(k_sch, ["build_test"])
    assert "예약" in msg and k_sch._gate.plan_grant is None and not app_sch.cards
    # auto 모드: 카드 안 뜸
    k_auto, _, app_auto, _ = _make_kernel(tmp_path, _ScriptedModel([]), approver=_FakeApprover(mode="auto"))
    msg = contract_hooks.propose_plan_grant(k_auto, ["build_test"])
    assert "자동" in msg and not app_auto.cards
    # 로컬: 사용자 거절 시 생성 안 됨
    k_no, _, app_no, _ = _make_kernel(tmp_path, _ScriptedModel([]), approver=_FakeApprover(approve=False))
    msg = contract_hooks.propose_plan_grant(k_no, ["build_test"])
    assert "거절" in msg and k_no._gate.plan_grant is None and len(app_no.cards) == 1
    assert app_no.cards[0].warning == PLAN_GRANT_WARNING
    # 로컬: 사용자 승인 시 메모리에만 생성, 규칙 파일에 쓰지 않음, 재제안으로 변경/연장 불가
    k_ok, _, app_ok, _ = _make_kernel(tmp_path, _ScriptedModel([]), approver=_FakeApprover(approve=True, checks={"build_test"}))
    msg = contract_hooks.propose_plan_grant(k_ok, ["build_test", "workspace_scripts"])
    assert k_ok._gate.plan_grant is not None and k_ok._gate.plan_grant.groups == frozenset({"build_test"})
    rules_file = tmp_path / "ohbuba_home" / "approvals" / "rules.yaml"
    assert not rules_file.exists()  # 규칙 파일에 절대 쓰지 않음
    msg2 = contract_hooks.propose_plan_grant(k_ok, ["read_queries", "workspace_scripts"])
    assert "이미" in msg2 and k_ok._gate.plan_grant.groups == frozenset({"build_test"})


def test_plan_grant_executes_without_card_and_audits(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    clk = FakeClock(1_700_000_000.0)
    audit = AuditLog(tmp_path / "audit.jsonl", "s1", clock=clk)
    app = _FakeApprover(approve=False)  # 카드가 뜨면 거절되도록 설정
    rules = RuleStore(tmp_path, clock=clk)
    gate = SafetyGate(approver=app, audit=audit, provenance=Provenance(), rules=rules)
    grant = create_plan_grant(str(ws), {"build_test"}, now=clk.time())
    gate.set_plan_grant(grant, run_id=1)
    env = ToolEnv(workspace=Workspace([ws]))
    tool = ShellRun()
    # 허용 범위 안 명령(swift build): 카드 없이 통과
    v_ok = gate.review(tool, {"command": "swift build"}, env, run_id=1, user_texts=[])
    assert v_ok.proceed is True and v_ok.carded is False and len(app.cards) == 0
    assert grant.used_runs == 1
    # 고위험/git push: 계속 카드(거절됨)
    v_push = gate.review(tool, {"command": "git push origin main"}, env, run_id=1, user_texts=[])
    assert v_push.proceed is False and len(app.cards) == 1
    # 감사 기록에 plan_grant_created, plan_grant_exec 기록됨
    import sqlite3
    with sqlite3.connect(tmp_path / "audit.jsonl") as conn:
        kinds = [row[0] for row in conn.execute("SELECT kind FROM audit").fetchall()]
    assert "plan_grant_created" in kinds and "plan_grant_exec" in kinds


# ===================================================================
# 4. 정지 보고 (§2-3)
# ===================================================================
def test_stop_report_for_three_reasons_and_no_raw_content(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohbuba_home"))
    # 1) 시간 한도 규칙 중단
    clk = FakeClock(1_700_000_000.0)
    model1 = _ScriptedModel([
        ModelResponse(text="", tool_calls=(ToolCall("c1", "files_read", json.dumps({"path": "README.md"})),), usage=Usage(10, 10)),
    ], clock=clk, step_sec=1000.0)
    k1, sink1, _, _ = _make_kernel(tmp_path, model1, clock=clk, raw_override={"run_time_limit_min": 15})
    k1.handle("읽어줘")
    t1 = sink1.responses[-1].text
    assert "[정지 보고]" in t1 and "조건②" in t1 and "/계속" in t1
    assert t1.index("[정지 보고]") < t1.index("/계속")
    assert str(tmp_path) not in t1  # 전체 경로 없음
    # 2) 승인 대기 한도
    app2 = _FakeApprover(pending_count=1, pending_wait_sec=1860.0)
    app2.limit_reached = "승인 대기 시간 합계가 30분을 넘었습니다."
    k2, sink2, _, _ = _make_kernel(tmp_path, _ScriptedModel([]), approver=app2)
    k2.handle("작업해줘")
    t2 = sink2.responses[-1].text
    assert "[정지 보고]" in t2 and "대기 중인 승인: 1건" in t2 and "31.0분" in t2
    # 3) 사용자 중지
    app3 = _FakeApprover()
    app3.stop_requested = True
    k3, sink3, _, _ = _make_kernel(tmp_path, _ScriptedModel([]), approver=app3)
    k3.handle("작업해줘")
    t3 = sink3.responses[-1].text
    assert "[정지 보고]" in t3 and "멈춘 이유" in t3


# ===================================================================
# 5. 완료 대조표와 되묻기 알림 (§2-3)
# ===================================================================
def test_completion_checklist_notifies_once_and_closes_plan_when_all_done(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohbuba_home"))
    model = _ScriptedModel([
        ModelResponse(text="", tool_calls=(ToolCall("c1", "files_read", json.dumps({"path": "README.md"})),), usage=Usage(10, 10)),
        ModelResponse(text="", tool_calls=(ToolCall("c2", "plan_set", json.dumps({
            "goal": "기능 구현", "steps": ["구현", "시험"], "completed_steps": 1,
            "requirements": ["1 | 기능 구현 | open | -"],
        })),), usage=Usage(10, 10)),
        ModelResponse(text="다 했습니다.", tool_calls=(), usage=Usage(10, 10)),  # open 남음 -> 알림 1회
        ModelResponse(text="", tool_calls=(ToolCall("c3", "plan_set", json.dumps({
            "goal": "기능 구현", "steps": ["구현", "시험"], "completed_steps": 2,
            "requirements": ["1 | 기능 구현 | done | 확인 완료"],
        })),), usage=Usage(10, 10)),
        ModelResponse(text="모두 마쳤습니다.", tool_calls=(), usage=Usage(10, 10)),
    ])
    k, sink, _, obs = _make_kernel(tmp_path, model)
    k.handle("기능을 구현해줘")
    ans = sink.responses[-1].text
    assert DISCLAIMER_LINE in ans
    assert "미완료 0개, 부분 완료 0개" in ans
    assert "| 1 | 기능 구현 | done | 확인 완료 |" in ans
    assert k._session.plan_status == "done"
    assert k._session.plan is not None and k._session.plan.completed == 2
    events = [r["kind"] for r in obs.rows("events")]
    assert events.count("requirements_open_notice") == 1


def test_scope_nudge_fires_once_and_skips_when_pending_approvals(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohbuba_home"))
    # 1) 질문으로 끝나고 open 요구사항 있음 -> 한 번만 되묻기 알림 + scope_nudge 이벤트
    model = _ScriptedModel([
        ModelResponse(text="", tool_calls=(ToolCall("c1", "files_read", json.dumps({"path": "README.md"})),), usage=Usage(10, 10)),
        ModelResponse(text="", tool_calls=(ToolCall("c2", "plan_set", json.dumps({
            "goal": "빌드와 시험", "steps": ["빌드", "시험"],
            "requirements": ["1 | 시험 실행 | open | -"],
        })),), usage=Usage(10, 10)),
        ModelResponse(text="이제 시험을 돌릴까요?", tool_calls=(), usage=Usage(10, 10)),  # scope_nudge 1회
        ModelResponse(text="그래도 계속할까요?", tool_calls=(), usage=Usage(10, 10)),  # open 알림 1회(scope_nudge 재발동 안 함)
        ModelResponse(text="여기까지 진행했습니다.", tool_calls=(), usage=Usage(10, 10)),
    ])
    k, sink, _, obs = _make_kernel(tmp_path, model)
    k.handle("빌드하고 시험까지 해줘")
    events = [r["kind"] for r in obs.rows("events")]
    assert events.count("scope_nudge") == 1
    assert k._session.plan_status == "partial"
    # 2) 대기 중인 승인이 있으면 되묻기 알림 나오지 않음