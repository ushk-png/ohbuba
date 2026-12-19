"""Rev 2.4 파트 A 결정 반영: 지켜보는 실행 1회 시간 15분(연장 가능), 1회 비용 상한(연장 없음). 가짜 모델·시계."""

from __future__ import annotations

import copy

import pytest

from ohbuba import config_schema
from ohbuba.config import DEFAULTS, Config
from ohbuba.errors import ConfigError
from ohbuba.models.fake import text_response, tool_response
from test_limit_review import last, reader, review, reviews, rig_for  # noqa: F401  (시험 도우미)

PRICES = {"default": {"input": 1000.0, "cached_input": 100.0, "output": 2000.0},
          "long_context": {"threshold_tokens": 200_000, "input": 1000.0, "cached_input": 100.0, "output": 2000.0}}


def test_defaults_leave_margin_30_minutes_soft_90_hard_and_15_dollars():
    c = Config()
    assert c.run_time_limit_min == 30 and c.raw["limits"]["hard_max_minutes"] == 90 and c.raw["limits"]["interactive_cost_usd"] == 15
    assert config_schema.CONFIG_VERSION == 13
    assert c.raw["limits"]["grace"]["level_interactive"] == 2  # 지켜보는 실행은 기본으로 "보통" 여유
    assert c.raw["limits"]["grace"]["levels"]["2"]["time_x"] == 3.0  # 30 × 3 = 90분 = 절대 상한
    assert c.raw["limits"]["plan_max_tokens"] == 600_000 and c.raw["budget"]["task_soft_limit_tokens"] == 4_000_000


@pytest.mark.usefixtures("legacy_limits")
def test_default_interactive_time_limit_can_now_be_extended_up_to_22_and_a_half_minutes(tmp_path, clock):
    rig = rig_for(tmp_path, clock, [
        reader(clock, "a.txt", 8), reader(clock, "b.txt", 8),   # 16분 → 한도 15분 도달
        review(minutes=10),                                      # 10분을 청해도 1.5배(+7.5분)까지만
        text_response("끝냈습니다"),
    ], (lambda c: (c.raw["limits"].__setitem__("time_extension_mode", "review"), c)[1])(Config()))
    rig.kernel.handle("읽어줘")
    assert last(rig).outcome == "answer" and len(reviews(rig)) == 1
    assert "시간 +7.5분" in last(rig).text  # 22.5분까지, 25분은 넘지 않는다


def test_interactive_cost_cap_stops_the_run_and_is_never_extended(tmp_path, clock):
    raw = copy.deepcopy(DEFAULTS)
    raw["budget"]["prices_usd_per_mtok"] = PRICES
    raw["budget"]["daily_usd"] = 100
    raw["limits"]["interactive_cost_usd"] = 5
    rig = rig_for(tmp_path, clock, [
        tool_response(("files_read", {"path": "a.txt"}), input_tokens=6_000, output_tokens=0),  # 환산 $6
        text_response("호출되면 안 됨"),
    ], Config(raw))
    rig.kernel.handle("읽어줘")
    resp = last(rig)
    assert resp.outcome == "error" and "비용 상한" in resp.text
    assert reviews(rig) == [] and len(rig.model.requests) == 1  # 모델에게 연장을 묻지 않고 더 호출하지 않는다


def test_interactive_cost_cap_below_the_cap_changes_nothing(tmp_path, clock):
    raw = copy.deepcopy(DEFAULTS)
    raw["budget"]["prices_usd_per_mtok"] = PRICES
    raw["budget"]["daily_usd"] = 100
    rig = rig_for(tmp_path, clock, [tool_response(("files_read", {"path": "a.txt"}), input_tokens=1_000, output_tokens=0),
                                    text_response("끝")], Config(raw))
    rig.kernel.handle("읽어줘")
    assert last(rig).outcome == "answer"


def test_interactive_cost_setting_is_validated_and_protected():
    from ohbuba.safety.scope import is_protected_key

    raw = copy.deepcopy(DEFAULTS)
    raw["limits"]["interactive_cost_usd"] = 0
    with pytest.raises(ConfigError, match="범위를 벗어남"):  # 범위를 벗어난 값은 오류(Rev 2.4 결정 3)
        config_schema.validate(raw, known_roots=frozenset(raw), known_keys={"limits": frozenset(raw["limits"])})
    assert is_protected_key("limits.interactive_cost_usd")


def test_limit_stops_are_not_counted_as_failures_since_rev_2_13():
    """Rev 2.13 S2(결정 4를 바꿈): 한도로 멈춘 예약은 연속 실패로 세지 않고, 끊지도 않는다. 횟수는 따로 보여 준다."""
    from ohbuba.schedule.limits import consecutive_failures, consecutive_limit_stops

    recs = [{"run_id": f"2026121{i}T000000Z", "status": s} for i, s in enumerate(["limit_stopped", "limit_stopped", "completed", "limit_stopped"])]
    assert consecutive_failures(recs) == 0 and consecutive_limit_stops(recs) == 1
    mixed = [{"run_id": f"2026121{i}T000000Z", "status": s} for i, s in enumerate(["error", "error", "limit_stopped"])]
    assert consecutive_failures(mixed) == 2 and consecutive_limit_stops(mixed) == 1
