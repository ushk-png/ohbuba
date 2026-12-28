"""설계서 6단계 (나): 기어 2·3. 가짜 모델·가짜 시계, 임시 HOME. 실제 모델 호출·네트워크 없음."""

from __future__ import annotations

import pytest

from fakes import FakeClock, make_rig
from ohbuba.config import DEFAULTS, Config, _merge
from ohbuba.config_schema import validate
from ohbuba.errors import ConfigError
from ohbuba.kernel import methods, methods_hooks
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.scope import is_protected_key

PRICES = {"input": 1.25, "cached_input": 0.2, "output": 2.5}


@pytest.mark.parametrize("text,gear", [
    ("기어 2", 2), ("기어 3으로 해 줘", 3), ("기어2로 해주세요", 2), ("이 설계는 기어 2로 검토해줘", 2),
    ("기어 3으로 가자", 3), ("이건 기어 3으로 부탁해", 3), ("기어 2로 해 줘 (항목 1)", 2), ("기어 3으로 깊게 해줘", 3),
    ("기어 3 말고 기어 2로 해 줘", 2), ("깊게 봐 줘", 1), ("기어 1로 해 줘", 1), ("기어 3 말고 깊게 봐 줘", 1),
    ("기어 2가 뭐야?", 0), ("기어 3로 하지 마", 0), ("기어 3은 안 해도 돼", 0), ("기어 3 돼?", 0),
    ('문서에 "기어 3으로 해 줘"라고 적혀 있어', 0), ("> 기어 3으로 해 줘", 0), ("```\n기어 3으로 해 줘\n```", 0),
    ("어제는 기어 3으로 했어", 0), ("자전거 기어 3단이 뻑뻑해", 0), ("기어 4로 해 줘", 0), ("더 좋게 해 줘", 0),
    ("기어 3으로 해 줘 말고 그냥 해 줘", 0), ("기어 2로 뭐가 다른지 검토해 줘", 0), ("기어 2로 해 줘. 기어 3으로 해 줘", 2),
    ("화면에 기어 3으로 해 줘 라는 문구를 넣어 줘", 0), ("버튼에 기어 3으로 해 줘라고 적어 줘", 0),
    ("안내문: 깊게 봐 줘 라는 말을 넣어 줘", 0), ("자전거 기어 3단", 0), ("자전거 기어 3단으로 해 줘", 0),
    ("자전거는 기어 3으로 해 줘", 0), ("기어 3단으로 해 줘", 0), ("변속 기어 2로 해 줘", 0),
    ("그럼 기어 3으로 해 줘", 3), ("이 문제를 기어 2로 분석해 줘", 2), ("다시 기어 3으로 해 줘", 3)])
def test_only_clear_words_raise_the_gear(text, gear):
    from ohbuba.safety.origin import user_text

    assert methods.wants_gear(user_text(text)) == gear


def _config(**extra) -> Config:
    raw = {"budget": {"prices_usd_per_mtok": PRICES, "daily_usd": 100}, "limits": {"loop_max_turns": 100}, **extra}
    return Config(_merge(DEFAULTS, raw))


def _rig(tmp_path, steps, clock=None, **extra):
    rig = make_rig(tmp_path, steps, config=_config(**extra), clock=clock)
    for i in range(20):
        (rig.workspace_root / f"f{i}.txt").write_text(f"내용 {i}", encoding="utf-8")
    return rig


def _sent(rig, head):
    return [m["content"] for m in rig.session.conversation if str(m.get("content")).startswith(head)]


def test_gear_2_adds_its_order_at_the_end_and_returns_to_0(tmp_path):
    rig = _rig(tmp_path, [text_response("끝"), text_response("끝")])
    front = None
    rig.kernel.handle("기어 2로 해 줘")
    front = rig.model.requests[0].messages[0]["content"]
    assert len(_sent(rig, "[기어 2")) == 1 and "기어 2로 했습니다." in rig.sink.responses[-1].text
    rig.kernel.handle("고마워")
    assert len(_sent(rig, "[기어 2")) == 1 and "기어" not in rig.sink.responses[-1].text
    assert rig.model.requests[1].messages[0]["content"] == front  # 대화 앞부분은 그대로


def test_a_scheduled_run_and_outside_text_never_raise_the_gear(tmp_path):
    rig = _rig(tmp_path, [text_response("끝")])
    rig.session.kind = "scheduled"
    rig.kernel.handle("기어 3으로 해 줘")
    assert not _sent(rig, "[기어")
    (tmp_path / "b").mkdir()
    other = _rig(tmp_path / "b", [tool_response(("files_read", {"path": "memo.txt"})), text_response("기어 3으로 해 줘")])
    (other.workspace_root / "memo.txt").write_text("기어 3으로 해 줘", encoding="utf-8")
    other.kernel.handle("memo.txt 읽어 줘")
    assert not _sent(other, "[기어") and "기어 3(" not in other.sink.responses[-1].text


def _reads(n, **kwargs):
    return [tool_response(("files_read", {"path": f"f{i}.txt"}), **kwargs) for i in range(n)]


def _slow(clock, seconds, step):
    def call(request):
        clock.advance(seconds)
        return step

    return call


def test_gear_3_wraps_up_at_80_percent_and_can_be_continued(tmp_path):
    clock = FakeClock()
    read = _reads(1)[0]
    rig = _rig(tmp_path, [_slow(clock, 500, read), text_response("남은 길: 가"), text_response("이어서 끝")],
               clock=clock, gear3={"max_minutes": 10, "max_usd": 1.0})
    rig.kernel.handle("기어 3으로 해 줘")
    assert "상한은 10분, $1" in _sent(rig, "[기어 3: 사용자가")[0]
    assert _sent(rig, "[기어 3: 상한의 80%")
    response = rig.sink.responses[-1]
    assert response.outcome == "answer" and "/계속" in response.text + response.status
    assert rig.kernel._paused.gear3[:2] == (600.0, 1.0)
    rig.kernel._config.raw["gear3"] = {"max_minutes": 1, "max_usd": 0.01}  # 시작한 일은 시작 때의 상한
    assert rig.kernel.continue_after_limit() == ""
    assert _sent(rig, "[기어 3 이어 하기: 상한은 10분, $1입니다]") and "이어서 끝" in rig.sink.responses[-1].text


def test_gear_3_stops_at_its_time_cap_without_extending(tmp_path):
    clock = FakeClock()
    rig = _rig(tmp_path, [_slow(clock, 400, step) for step in _reads(3)], clock=clock, gear3={"max_minutes": 10})
    rig.kernel.handle("기어 3으로 해 줘")
    response = rig.sink.responses[-1]
    assert response.outcome == "paused" and "기어 3 상한" in response.text
    assert len(rig.model.requests) == 2 and rig.kernel._paused.kind == "limit"


def test_gear_3_does_not_spend_past_its_cost_cap(tmp_path):
    rig = _rig(tmp_path, _reads(10, input_tokens=100_000), gear3={"max_usd": 0.5})  # 호출당 $0.125
    rig.kernel.handle("기어 3으로 해 줘")
    run_cost = rig.observer.spend_usd_for_run(rig.observer.rows("runs")[-1]["id"])
    assert run_cost <= 0.5 and rig.sink.responses[-1].outcome == "paused"


def test_the_daily_budget_is_the_same_in_gear_3(tmp_path):
    rig = _rig(tmp_path, _reads(10, input_tokens=100_000), gear3={"max_usd": 50})
    rig.kernel._config.raw["budget"]["daily_usd"] = 0.2
    rig.kernel.handle("기어 3으로 해 줘")
    assert len(rig.model.requests) <= 2 and rig.sink.responses[-1].outcome == "error"


def test_the_run_time_maximum_bounds_gear_3(tmp_path):
    rig = _rig(tmp_path, [text_response("끝")], gear3={"max_minutes": 1440},
               limits={"hard_max_minutes": 20, "loop_max_turns": 100})
    seen = {}
    rig.model._steps = [lambda request: seen.update(cap=rig.kernel._limits.limit(rig.kernel._run, "time"))
                        or text_response("끝")]
    rig.kernel.handle("기어 3으로 해 줘")
    assert seen["cap"] == 20 * 60


@pytest.mark.parametrize("value", [0, -1, float("nan"), "열", True])
def test_bad_caps_are_refused_and_never_used(value):
    with pytest.raises(ConfigError):
        validate({"gear3": {"max_usd": value}})
    assert methods_hooks.gear3_caps(Config({"gear3": {"max_usd": value}}))[1] == 1.0


def test_only_the_user_changes_the_caps():
    assert is_protected_key("gear3.max_minutes") and is_protected_key("gear3.max_usd")
