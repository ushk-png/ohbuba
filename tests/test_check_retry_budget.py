"""완료 검사 재시도 토큰 상한(2F-36): 실행 전체 누적이 아니라 첫 검사 실패 뒤 재시도에 쓴 토큰과 비교한다."""

from __future__ import annotations

import copy

from fakes import FakeClock, make_rig
from ohbuba.config import Config
from ohbuba.kernel.work_contract import Requirement
from ohbuba.models.fake import text_response

BIG = 6_000_000  # 상한(400,000)을 크게 넘은 누적 토큰(맥락 상한에 걸리지 않게 출력 토큰으로 만든다)


def cfg(daily_usd: float = 10_000) -> Config:
    """긴 누적 토큰이 실행당 비용 한도(interactive_cost_usd)와 하루 예산에 먼저 걸리지 않게 올린 설정. 재시도 토큰 상한은 기본값 그대로."""
    raw = copy.deepcopy(Config().raw)
    raw["limits"]["interactive_cost_usd"] = 10_000
    raw["budget"]["daily_usd"] = daily_usd
    return Config(raw=raw)


def fails_until(passing_call: int):
    """n번째 검사부터 통과하는 가짜 검사. 실패 문구는 매번 달라 '비슷한 실패' 중단에 걸리지 않는다."""
    seen = {"n": 0}

    def check(_session):
        seen["n"] += 1
        return None if seen["n"] >= passing_call else f"서로 다른 실패 번호 {seen['n']}"

    return check


def retry_details(rig) -> list[str]:
    rows = rig.observer._db.execute("SELECT detail FROM events WHERE kind = 'check_retry' ORDER BY id").fetchall()
    return [r["detail"] for r in rows]


def test_small_retry_after_huge_cumulative_tokens_still_happens(tmp_path):  # 기준 2
    rig = make_rig(tmp_path, [text_response("첫 답", output_tokens=BIG), text_response("고친 답", output_tokens=1000)],
                   checks=[fails_until(2)], config=cfg())
    rig.kernel.handle("x")
    assert len(rig.model.requests) == 2  # 고치기 전에는 첫 실패에서 바로 멈춰 1
    assert rig.sink.responses[-1].outcome == "answer"
    assert retry_details(rig)[0].endswith("재시도토큰=0")


def test_retry_tokens_over_cap_stop_with_check_failed_and_unchecked_answer(tmp_path):  # 기준 3
    rig = make_rig(tmp_path, [text_response("첫 답", output_tokens=BIG),
                              text_response("둘째 답", output_tokens=450_000)],
                   checks=[fails_until(99)], config=cfg())
    rig.kernel.handle("x")
    last = rig.sink.responses[-1]
    assert len(rig.model.requests) == 2 and last.outcome == "error"
    assert "재시도 토큰 상한" in last.text and "검사 실패" in last.text and "둘째 답" in last.text


def test_cap_value_is_unchanged():  # 상한 값(400,000)은 그대로
    assert Config().limit("check_retry_max_tokens") == 400_000


def test_retry_count_cap_still_applies_with_huge_cumulative(tmp_path):  # 기준 4: 횟수 3
    rig = make_rig(tmp_path, [text_response(str(i), output_tokens=BIG if i == 0 else 100) for i in range(8)],
                   checks=[fails_until(99)], config=cfg())
    rig.kernel.handle("x")
    assert len(rig.model.requests) == 4  # 처음 1번 + 재시도 3번
    assert "재시도가 상한" in rig.sink.responses[-1].text


def test_similar_failure_still_stops_early_with_huge_cumulative(tmp_path):  # 기준 4: 비슷한 실패
    rig = make_rig(tmp_path, [text_response(str(i), output_tokens=BIG if i == 0 else 100) for i in range(8)],
                   checks=[lambda _s: "같은 실패"], config=cfg())
    rig.kernel.handle("x")
    assert len(rig.model.requests) == 2 and "되풀이" in rig.sink.responses[-1].text


def test_daily_cost_limit_still_stops_a_retry(tmp_path):  # 기준 4: 비용
    rig = make_rig(tmp_path, [text_response("첫 답", output_tokens=BIG), text_response("고친 답", output_tokens=1000)],
                   checks=[fails_until(2)], config=cfg(daily_usd=0.01))
    rig.kernel.handle("x")
    assert len(rig.model.requests) == 1 and rig.sink.responses[-1].outcome == "error"


def test_time_limit_still_stops_a_retry(tmp_path):  # 기준 4: 시간
    clock = FakeClock()
    state = {"n": 0}

    def slow_fail(_session):
        state["n"] += 1
        clock.advance(60 * 60)  # 실행 시간이 상한을 넘는다
        return "느린 실패"

    rig = make_rig(tmp_path, [text_response("첫 답", output_tokens=BIG), text_response("고친 답", output_tokens=1000)],
                   checks=[slow_fail], clock=clock, config=cfg())
    rig.kernel.handle("x")
    assert len(rig.model.requests) == 1 and rig.sink.responses[-1].outcome != "answer"


def test_base_is_kept_in_a_run_and_cleared_when_the_check_passes(tmp_path):  # 기준 5
    # 요구사항 미표시 알림이 통과한 답 뒤에 루프를 한 번 더 돌게 한다 → 같은 실행 안에서 통과 뒤 새 실패가 생긴다
    calls = {"n": 0}

    def check(_session):
        calls["n"] += 1
        return {1: "첫 실패", 3: "통과 뒤 새 실패"}.get(calls["n"])

    steps = [text_response("a", output_tokens=BIG), text_response("b", output_tokens=300_000),
             text_response("c", output_tokens=300_000), text_response("d", output_tokens=300_000)]
    rig = make_rig(tmp_path, steps, checks=[check], config=cfg())
    rig.session.requirements = (Requirement(1, "무언가", "open"),)
    rig.kernel.handle("x")
    # 1번째 답 실패(기준점=BIG) → 재시도 b 통과(기준점 지움, 알림으로 한 번 더) → c 실패: 새 기준점. 지우지 않았다면
    # 기준점 BIG 이후 b+c = 600,000 > 400,000이라 멈췄을 것이다. 새 기준점이면 0이라 재시도가 이어져 d까지 간다
    assert len(rig.model.requests) == 4
    details = retry_details(rig)
    assert details[0].endswith("재시도토큰=0") and details[-1].endswith("재시도토큰=0")
    assert rig.sink.responses[-1].outcome == "answer"


def test_base_is_kept_across_retries_in_one_run(tmp_path):  # (i): 한 실행 안에서는 기준점 유지
    rig = make_rig(tmp_path, [text_response("a", output_tokens=BIG), text_response("b", output_tokens=250_000),
                              text_response("c", output_tokens=250_000), text_response("d", output_tokens=100)],
                   checks=[fails_until(99)], config=cfg())
    rig.kernel.handle("x")
    # 재시도 b 250,100 → 허용(재시도토큰 기록), c 뒤 500,200 > 400,000 → 멈춤. 새 실패마다 기준점을 옮겼다면 d까지 갔을 것이다
    assert len(rig.model.requests) == 3
    assert "재시도 토큰 상한" in rig.sink.responses[-1].text
    assert retry_details(rig)[1].endswith("재시도토큰=250100")
