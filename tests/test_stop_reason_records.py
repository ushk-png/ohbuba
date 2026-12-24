"""2F-50 PR-1: 모든 멈춤 경로가 같은 모양의 `stop_reason` 기록을 실행당 1건 남긴다.

가짜 모델, 가짜 시계, 임시 HOME. 실제 모델 호출 없음. 기록은 코드와 숫자뿐이다.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import Config
from ohbuba.errors import ModelError, OhbubaError
from ohbuba.kernel import stopreason
from ohbuba.models.fake import text_response, tool_response
from ohbuba.models.recovery import ProviderPause


def records(rig) -> list[dict[str, Any]]:
    return [json.loads(r["detail"]) for r in rig.observer.rows("events") if r["kind"] == stopreason.EVENT_KIND]


def one(rig) -> dict[str, Any]:
    got = records(rig)
    assert len(got) == 1, got  # 한 번의 멈춤은 기록 1건
    return got[0]


# ---------------------------------------------------------------- 기록 함수 자체
def test_detail_keeps_only_codes_and_numbers_and_rejects_unknown_reasons():
    text = stopreason.detail("budget_limit", "budget.daily_usd", 12.123456, 10, "usd")
    assert stopreason.parse(text) == {"reason": "budget_limit", "setting": "budget.daily_usd", "used": 12.1235,
                                      "limit": 10, "unit": "usd"}
    assert stopreason.parse(stopreason.detail("user_stop")) == {"reason": "user_stop"}
    assert "used" not in stopreason.parse(stopreason.detail("user_stop", used="~/secret.txt", limit=True))
    with pytest.raises(ValueError):
        stopreason.detail("not_a_reason")
    assert stopreason.parse("깨진 글") is None and stopreason.parse(json.dumps({"reason": "x"})) is None


# ---------------------------------------------------------------- 경로별
def test_budget_limit_is_recorded_with_key_used_and_limit(tmp_path):
    raw = Config().raw
    raw["budget"]["daily_usd"] = 0.0001
    raw["limits"]["interactive_cost_usd"] = 10_000
    rig = make_rig(tmp_path, [tool_response(("files_search", {"pattern": "x"}), input_tokens=100_000, output_tokens=5000),
                              text_response("오면 안 됨")], config=Config(raw=raw))
    rig.kernel.handle("x")
    rec = one(rig)
    assert rec["reason"] == "budget_limit" and rec["setting"] == "budget.daily_usd" and rec["unit"] == "usd"
    assert rec["used"] >= rec["limit"] == 0.0001
    assert rig.observer.rows("runs")[0]["status"] == "budget_limit"


def test_context_limit_is_recorded(tmp_path):
    raw = Config().raw
    raw["context"]["working_set_max_tokens"] = 200
    rig = make_rig(tmp_path, [text_response("오면 안 됨")], config=Config(raw=raw))
    rig.kernel.handle("가" * 1000)
    rec = one(rig)
    assert rec["reason"] == "context_limit" and rec["setting"] == "context.working_set_max_tokens"
    assert rec["unit"] == "tokens" and rec["used"] > rec["limit"] == 200


def test_user_stop_is_recorded(tmp_path):
    approver = ScriptedApprover(True)
    approver.stop_requested = True
    rig = make_rig(tmp_path, [text_response("오면 안 됨")], approver=approver)
    rig.kernel.handle("x")
    assert one(rig) == {"reason": "user_stop"}


def test_approval_limit_is_recorded_with_the_gateway_values(tmp_path):
    approver = ScriptedApprover(True)
    approver.limit_reached = "승인 요청이 한 작업에 3건을 넘었습니다."
    approver.limit_info = ("approvals.max_approvals_per_task", 4, 3, "count")
    rig = make_rig(tmp_path, [text_response("오면 안 됨")], approver=approver)
    rig.kernel.handle("x")
    assert one(rig) == {"reason": "approval_limit", "setting": "approvals.max_approvals_per_task", "used": 4,
                        "limit": 3, "unit": "count"}


def test_approval_limit_without_gateway_values_still_records_the_reason(tmp_path):
    approver = ScriptedApprover(True)
    approver.limit_reached = "승인 대기 시간 합계가 30분을 넘었습니다."
    rig = make_rig(tmp_path, [text_response("오면 안 됨")], approver=approver)
    rig.kernel.handle("x")
    assert one(rig) == {"reason": "approval_limit"}


def test_time_limit_is_recorded_in_minutes(tmp_path, clock):
    raw = Config().raw
    raw["run_time_limit_min"] = 5
    raw["limits"]["grace"]["level_interactive"] = 0
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("a\n", encoding="utf-8")

    def slow(_req):
        clock.advance(6 * 60)
        return tool_response(("files_read", {"path": "a.txt"}))

    rig = make_rig(tmp_path, [slow, text_response("오면 안 됨")], clock=clock, config=Config(raw=raw), workspace_root=ws)
    rig.kernel.handle("읽어줘")
    rec = one(rig)
    assert rec["reason"] == "time_limit" and rec["setting"] == "run_time_limit_min" and rec["unit"] == "min"
    assert rec["used"] >= rec["limit"] == 5


def test_interactive_cost_limit_is_recorded(tmp_path):
    raw = Config().raw
    raw["limits"]["interactive_cost_usd"] = 0.0001
    raw["limits"]["grace"]["level_interactive"] = 0
    raw["budget"]["daily_usd"] = 10_000
    rig = make_rig(tmp_path, [tool_response(("files_search", {"pattern": "x"}), input_tokens=100_000, output_tokens=5000),
                              text_response("오면 안 됨")], config=Config(raw=raw))
    rig.kernel.handle("x")
    rec = one(rig)
    assert rec["reason"] == "cost_limit" and rec["setting"] == "limits.interactive_cost_usd" and rec["unit"] == "usd"


def test_repeated_calls_are_recorded_as_loop_stop(tmp_path, clock):
    raw = Config().raw
    raw["run_time_limit_min"] = 5
    raw["limits"]["grace"]["level_interactive"] = 1
    raw["limits"]["time_extension_mode"] = "review"
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("a\n", encoding="utf-8")

    def read(_req):
        clock.advance(2 * 60)
        return tool_response(("files_read", {"path": "a.txt"}))

    rig = make_rig(tmp_path, [read] * 3 + [text_response("오면 안 됨")], clock=clock, config=Config(raw=raw),
                   workspace_root=ws)
    rig.kernel.handle("읽어줘")
    rec = one(rig)
    assert rec["reason"] == "loop_stop" and rec["cause"] == "time" and rec["unit"] == "min"


def test_model_error_is_recorded(tmp_path):
    def boom_model(_req):
        raise ModelError("호출 실패", "시험", "다시")

    rig = make_rig(tmp_path, [boom_model])
    rig.kernel.handle("x")
    assert one(rig)["reason"] == "model_error"


def test_internal_error_is_recorded(tmp_path):
    def boom_internal(_req):
        raise RuntimeError("시험용 버그")

    rig = make_rig(tmp_path, [boom_internal])
    rig.kernel.handle("x")
    assert one(rig) == {"reason": "internal_error", "cause": "RuntimeError"}


def test_provider_pause_is_recorded(tmp_path):
    def pause(_req):
        raise ProviderPause("사용량 소진", "시험", "재개", kind="quota")

    rig = make_rig(tmp_path, [pause])
    rig.kernel.handle("x")
    assert one(rig) == {"reason": "paused", "setting": "provider.on_quota_exhausted", "cause": "quota"}


def test_check_failed_records_which_limit_stopped_the_retries(tmp_path):
    n = {"i": 0}

    def check(_s):
        n["i"] += 1
        return f"서로 다른 실패 {n['i']}"

    raw = Config().raw
    raw["limits"]["interactive_cost_usd"] = 10_000
    raw["budget"]["daily_usd"] = 10_000
    rig = make_rig(tmp_path, [text_response(str(i)) for i in range(8)], checks=[check], config=Config(raw=raw))
    rig.kernel.handle("x")
    rec = one(rig)
    assert rec["reason"] == "check_failed" and rec["setting"] == "limits.check_retries" and rec["unit"] == "count"
    assert rec["used"] >= rec["limit"]


def test_check_failed_for_a_repeated_failure_has_no_setting(tmp_path):
    rig = make_rig(tmp_path, [text_response(str(i)) for i in range(8)], checks=[lambda _s: "같은 실패"])
    rig.kernel.handle("x")
    rec = one(rig)
    assert rec["reason"] == "check_failed" and "setting" not in rec and rec["used"] == 2


# ---------------------------------------------------------------- 가리기, 실패 주입, 호환
def test_records_never_contain_paths_commands_or_addresses(tmp_path):
    approver = ScriptedApprover(True)
    approver.stop_requested = True
    rig = make_rig(tmp_path, [text_response("x")], approver=approver)
    rig.kernel.handle("/Users/someone/private.txt 를 mail@example.com 으로 보내줘: rm -rf /")
    text = "".join(r["detail"] for r in rig.observer.rows("events") if r["kind"] == stopreason.EVENT_KIND)
    assert text and not re.search(r"/Users|@|rm -rf|private|someone", text)


def test_a_failing_recorder_does_not_break_the_stop(tmp_path, monkeypatch):
    approver = ScriptedApprover(True)
    approver.stop_requested = True
    rig = make_rig(tmp_path, [text_response("x")], approver=approver)
    real = rig.observer.record_event

    def failing(run_id, kind, detail=""):
        if kind == stopreason.EVENT_KIND:
            raise OSError("디스크 오류")
        return real(run_id, kind, detail)

    monkeypatch.setattr(rig.observer, "record_event", failing)
    rig.kernel.handle("x")
    resp = rig.sink.responses[0]
    assert resp.outcome == "error" and rig.observer.rows("runs")[0]["status"] == "user_stop"
    assert records(rig) == []


def test_existing_events_are_still_written(tmp_path):
    approver = ScriptedApprover(True)
    approver.stop_requested = True
    rig = make_rig(tmp_path, [text_response("x")], approver=approver)
    rig.kernel.handle("x")
    kinds = [r["kind"] for r in rig.observer.rows("events")]
    assert "user_stop" in kinds and stopreason.EVENT_KIND in kinds
    assert isinstance(OhbubaError, type)


# ---------------------------------------------------------------- 예약(무인) 실행과 도구 목록 변경
def _unattended(rig):
    """진짜 무인 실행 승인자(UnattendedApprover)를 커널에 붙인다. 모델 호출 없음."""
    from types import SimpleNamespace

    from ohbuba.config import ohbuba_home
    from ohbuba.schedule.unattended import UnattendedApprover

    sched = SimpleNamespace(approval_scope=[], on_approval_needed="stop", memory="read", grace_level=0)
    ua = UnattendedApprover(sched, ohbuba_home=ohbuba_home())
    rig.kernel._unattended = ua
    rig.kernel._approver = ua
    return ua


def test_unattended_step_limit_is_recorded(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("a\n", encoding="utf-8")
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "a.txt"})), text_response("오면 안 됨")],
                   workspace_root=ws)
    _unattended(rig).max_steps = 1
    rig.kernel.handle("읽어줘")
    rec = one(rig)
    assert rec["reason"] == "step_limit" and rec["setting"] == "schedule_item.limits.max_steps"
    assert rec["unit"] == "steps" and rec["used"] >= rec["limit"] == 1


def test_unattended_cost_limit_is_recorded(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("files_search", {"pattern": "x"}), input_tokens=100_000, output_tokens=5000),
                              text_response("오면 안 됨")])
    _unattended(rig).max_cost_usd = 0.0001
    rig.kernel.handle("x")
    rec = one(rig)
    assert rec["reason"] == "cost_limit" and rec["setting"] == "schedule_item.limits.max_cost_usd"
    assert rec["unit"] == "usd" and rec["used"] >= rec["limit"]


def test_unattended_approval_needed_is_recorded(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("files_search", {"pattern": "x"})), text_response("오면 안 됨")])
    _unattended(rig).stop_reason = "승인이 필요한 작업이 있었습니다"
    rig.kernel.handle("x")
    assert one(rig) == {"reason": "approval_needed"}


def test_tools_changed_is_recorded(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("files_search", {"pattern": "x"})), text_response("오면 안 됨")])
    original = rig.kernel._tools.definitions
    real = rig.kernel._tools.run_prepared

    def mutated():
        defs = copy.deepcopy(original())
        defs[0]["function"]["description"] += " 바뀜"
        return defs

    def run_prepared(*a, **k):
        rig.kernel._tools.definitions = mutated
        return real(*a, **k)

    rig.kernel._tools.run_prepared = run_prepared
    rig.kernel.handle("x")
    assert one(rig) == {"reason": "tools_changed"}
