"""2F-30: 한도 연장 검토의 승인 대기 기준은 카드 만료를 따른다. 조사 도구가 아닌 도구도 같은 인자·같은 결과일 때만
"진전 없는 반복"으로 센다."""

from __future__ import annotations

import json
from pathlib import Path

from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.kernel import limitctl
from ohbuba.kernel import limitreview as lr
from ohbuba.models.base import ModelResponse, ToolCall, Usage
from test_2f13_work_contract_and_plan_grant import (
    FakeClock,
    _FakeApprover,
    _make_kernel,
    _ScriptedModel,
)

CARD_TTL_SEC = ApprovalPolicy().card_ttl_min * 60
RULE_KW = dict(now_mono=300.0, run_cost=1.0, run_cost_cap=15.0, spent_today=1.0, daily_usd=30.0,
               stream_repeat_triggered=False, base_sec=900.0, granted_sec=0.0, wall_elapsed_sec=900.0,
               hard_max_sec=5400.0)
GOOD_HIST = [lr.Step("files_edit", "k1", True, progress="file_changed", detail="a.py", ts=250.0, result_digest="d1")]


def _env(tmp_path: Path, monkeypatch) -> FakeClock:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohbuba_home"))
    return FakeClock(1_700_000_000.0)


def _read_three_files(clk: FakeClock) -> _ScriptedModel:
    """첫 응답에서 파일 3개를 읽고(진전 신호), 15분을 넘겨 시간 한도에 닿은 뒤 답을 낸다."""
    return _ScriptedModel([
        ModelResponse(text="", tool_calls=tuple(
            ToolCall(f"c{i}", "files_read", json.dumps({"path": p})) for i, p in enumerate(("README.md", "a.txt", "b.txt"))
        ), usage=Usage(10, 10)),
        ModelResponse(text="끝냈습니다.", tool_calls=(), usage=Usage(10, 10)),
    ], clock=clk, step_sec=950.0)


def _last_review() -> dict:
    return limitctl.read_log(1)[0]


# ------------------------------------------------------------------ 항목 A: 승인 대기 기준 = 카드 만료
def test_wait_rule_follows_card_ttl_not_a_fixed_ten_minutes():
    assert CARD_TTL_SEC > 12 * 60  # 카드는 12분째 아직 살아 있다
    alive = lr.evaluate_time_extension_rules(GOOD_HIST, pending_approval_wait_sec=12 * 60.0, **RULE_KW)
    assert alive.allowed and alive.metrics["c5_wait_ok"]
    expired = lr.evaluate_time_extension_rules(GOOD_HIST, pending_approval_wait_sec=CARD_TTL_SEC + 60, **RULE_KW)
    assert not expired.allowed and any("조건⑤" in f for f in expired.failed_reasons)


def test_extension_not_refused_while_card_alive_at_12_minutes(tmp_path: Path, monkeypatch):
    clk = _env(tmp_path, monkeypatch)
    app = _FakeApprover(pending_wait_sec=12 * 60.0)
    k, sink, _, _ = _make_kernel(tmp_path, _read_three_files(clk), approver=app, clock=clk,
                                 raw_override={"run_time_limit_min": 15})
    k.handle("파일을 확인해줘")
    assert sink.responses[-1].outcome == "answer"
    review = _last_review()
    assert review["result"] == "extended" and review["metrics"]["c5_wait_ok"] is True


def test_extension_refused_after_card_expiry(tmp_path: Path, monkeypatch):
    clk = _env(tmp_path, monkeypatch)
    app = _FakeApprover(pending_wait_sec=CARD_TTL_SEC + 60)
    k, sink, _, _ = _make_kernel(tmp_path, _read_three_files(clk), approver=app, clock=clk,
                                 raw_override={"run_time_limit_min": 15})
    k.handle("파일을 확인해줘")
    assert sink.responses[-1].outcome != "answer"
    review = _last_review()
    assert review["result"] == "stopped" and "조건⑤" in review["reason"]


def test_card_ttl_comes_from_the_gateway_policy_that_makes_cards(tmp_path: Path, monkeypatch):
    clk = _env(tmp_path, monkeypatch)
    app = _FakeApprover(pending_wait_sec=18 * 60.0)
    app.policy = ApprovalPolicy(card_ttl_min=20)  # 카드를 만드는 게이트웨이가 20분으로 설정됨
    k, sink, _, _ = _make_kernel(tmp_path, _read_three_files(clk), approver=app, clock=clk,
                                 raw_override={"run_time_limit_min": 15})
    k.handle("파일을 확인해줘")
    assert sink.responses[-1].outcome == "answer"
    assert _last_review()["result"] == "extended"


# ------------------------------------------------------------------ 항목 B: 반복 정지 오탐
def test_same_command_same_result_five_times_still_stops():
    same = [lr.Step("shell_run", "git status", True, ts=290.0, result_digest="same") for _ in range(5)]
    res = lr.evaluate_time_extension_rules(GOOD_HIST + same, pending_approval_wait_sec=0.0, **RULE_KW)
    assert not res.allowed and any("조건③" in f for f in res.failed_reasons)


def test_status_check_with_changing_result_is_not_a_repeat():
    status = [lr.Step("shell_run", "git status", True, ts=290.0, result_digest=f"r{i}") for i in range(9)]
    assert lr.max_consecutive_tool(status)[1] == 1
    res = lr.evaluate_time_extension_rules(status, pending_approval_wait_sec=0.0, **RULE_KW)
    assert res.allowed, res.failed_reasons


def test_2f29_nine_different_commands_do_not_stop_by_repeat_rule(tmp_path: Path, monkeypatch):
    """2F-29 재현: 시간 한도 5분, 셸 호출마다 0.7분, 서로 다른 명령 9번. 예전에는 조건③으로 멈췄다."""
    clk = _env(tmp_path, monkeypatch)
    model = _ScriptedModel([
        *(ModelResponse(text="", tool_calls=(ToolCall(f"s{i}", "shell_run", json.dumps({"command": f"echo step{i}"})),),
                        usage=Usage(10, 10)) for i in range(9)),
        ModelResponse(text="명령 9개를 모두 실행했습니다.", tool_calls=(), usage=Usage(10, 10)),
    ], clock=clk, step_sec=42.0)
    k, sink, _, obs = _make_kernel(tmp_path, model, clock=clk, raw_override={"run_time_limit_min": 5})
    k.handle("명령 9개를 차례로 실행해줘")
    assert model.calls == 10
    assert sink.responses[-1].outcome == "answer"
    review = _last_review()
    assert review["result"] == "extended" and review["metrics"]["c3_no_repeat_ok"] is True
    assert "limit_extended_by_rule" in [r["kind"] for r in obs.rows("events")]
