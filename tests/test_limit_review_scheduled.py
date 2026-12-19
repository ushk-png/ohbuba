"""Rev 2.3 / 2-B 연동: 예약 실행의 한도 재검토. 사용자가 없으므로 연장 횟수를 다 쓰면 카드 없이 상태를 저장하고 멈춘다.

가짜 모델, 가짜 시계, 임시 HOME, 가짜 PATH. 실제 모델 호출은 없다.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from fakes import FakeClock  # noqa: F401
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import FakeModel, text_response, tool_response
from ohbuba.schedule.store import ScheduleStore
from test_2b3_limits import Reader, isolated, make, run_direct, runner_for, scfg, seed_cost  # noqa: F401


def review(minutes=0.0, cost=0.2, steps=2, evidence=("fake_read를 읽음",)):
    return text_response(json.dumps({
        "verdict": "extend", "remaining_work": "남은 읽기", "remaining_steps_estimate": steps,
        "extra_minutes": minutes, "extra_cost_usd": cost, "evidence": list(evidence)}, ensure_ascii=False))


def costly():
    return tool_response(("fake_read", {}), input_tokens=100_000, output_tokens=20_000)  # 약 $0.32(맥락 상한 120k 아래)


@pytest.mark.usefixtures("legacy_limits")
def test_scheduled_cost_limit_is_extended_within_the_schedules_grace_level(tmp_path, clock, monkeypatch):
    from ohbuba import config as cfg

    monkeypatch.setitem(cfg.DEFAULTS["context"], "auto_compact_tokens", 1_000_000)  # 한도 시험: 자동 압축(2F-14)이 끼지 않게
    reader = Reader()
    status, record, model = run_direct(tmp_path, clock, [costly(), review(cost=0.2), text_response("끝")],
                                       extra_tools=[reader], limits={"max_cost_usd": 0.25}, grace_level=2)
    assert status == "completed" and reader.calls == 1
    assert [r.purpose for r in model.requests].count("limit_review") == 1
    assert "한도 연장(자동)" in record["result"] and "비용 +$0.25" in record["result"]  # 0.25 → 2배(0.5) 상한까지
    assert record["cost_usd"] > 0.3


@pytest.mark.usefixtures("legacy_limits")
def test_scheduled_run_stops_and_saves_state_when_extensions_are_used_up(tmp_path, clock):
    reader = Reader()
    steps = [costly(), review(cost=0.2), tool_response(("fake_read", {"x": 1}), input_tokens=100_000, output_tokens=20_000),
             review(cost=0.2), text_response("오면 안 됨")]
    status, record, model = run_direct(tmp_path, clock, steps, extra_tools=[reader], limits={"max_cost_usd": 0.25})
    assert status == "limit_stopped" and record["run_status"] == "cost_limit"  # "paused"(전체 정지)가 아니다
    assert record["outcome"] != "paused"
    assert "연장 횟수를 모두 사용했습니다" in record["result"] and "예약 실행은 확인할 사람이 없어 멈춥니다" in record["result"]
    snaps = list((ohbuba_home() / "paused").glob("*.json"))
    assert len(snaps) == 1  # 상태를 저장하고 멈춘다
    assert "한도 연장(자동)" in record["result"]  # 연장했던 사실도 결과에 남는다


def test_scheduled_cost_extension_never_passes_the_schedule_or_total_caps(tmp_path, clock):
    store = ScheduleStore(ohbuba_home(), scfg())
    make(store, tmp_path, limits={"max_cost_usd": 1.0})
    now = datetime.fromtimestamp(clock.t, UTC)
    seed_cost(store, "s1", now, 1.8)  # 예약별 하루 상한 $2의 남은 금액 $0.2 = 1회 비용 허용량이자 연장 한도
    rid = "20261216T000000Z"
    store.claim_run("s1", rid, {"schedule_id": "s1", "run_id": rid, "status": "running"})
    model = FakeModel([costly(), review(cost=5.0), text_response("오면 안 됨")])
    runner, observer = runner_for(store, model, clock, [Reader()])
    try:
        status = runner(store.load("s1"), {"schedule_id": "s1", "run_id": rid})
    finally:
        observer.close()
    rec = store.runs("s1")[-1]
    assert status == "limit_stopped" and rec["cost_allowance_usd"] <= 0.2001
    assert [r.purpose for r in model.requests].count("limit_review") == 0  # 더 늘릴 수 없으면 재검토 호출도 하지 않는다
    assert "비용 상한이나 하루 예산에 닿았습니다" in rec["result"]


def test_schedule_grace_level_zero_is_the_old_hard_stop_and_is_saved_in_the_file(tmp_path, clock):
    status, record, model = run_direct(tmp_path, clock, [costly(), text_response("오면 안 됨")], extra_tools=[Reader()],
                                       limits={"max_cost_usd": 0.25}, grace_level=0)
    assert status == "limit_stopped" and "limit_review" not in [r.purpose for r in model.requests]
    store = ScheduleStore(ohbuba_home(), scfg())
    assert "\ngrace_level: 0" in store.path("s1").read_text(encoding="utf-8") and store.load("s1").grace_level == 0
    make(store, tmp_path, sid="s2")
    assert "\ngrace_level" not in store.path("s2").read_text(encoding="utf-8")  # 기존 파일 모양 유지
