"""같은 실패 호출 차단과 단계 순서 강제."""

from __future__ import annotations

import pytest

from fakes import make_rig
from ohbuba.config import DEFAULTS, Config, _merge
from ohbuba.context import Plan
from ohbuba.kernel import guards
from ohbuba.models.fake import text_response, tool_response


@pytest.fixture
def rig_factory(tmp_path):
    return lambda steps, **kwargs: make_rig(tmp_path, steps, **kwargs)


def tool_msgs(rig):
    return [m["content"] for m in rig.kernel._session.conversation if m["role"] == "tool"]


MISSING = ("files_read", {"path": "없는 파일.txt"})


def test_third_identical_failure_is_not_run(rig_factory):
    rig = rig_factory([tool_response(MISSING), tool_response(MISSING), tool_response(MISSING), text_response("끝")])
    rig.kernel.handle("읽어줘")
    msgs = tool_msgs(rig)
    assert "실행하지 않음" not in msgs[1] and "같은 호출을 실행하지 않음" in msgs[2]
    assert any(e["kind"] == "repeat_blocked" for e in rig.observer.rows("events"))


def test_a_successful_write_lets_the_same_call_run_again(rig_factory):
    write = ("files_edit", {"path": "없는 파일.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "생김"})
    rig = rig_factory([tool_response(MISSING), tool_response(MISSING), tool_response(write),
                       tool_response(MISSING), text_response("끝")])
    rig.kernel.handle("만들고 읽어줘")
    assert "생김" in tool_msgs(rig)[3], tool_msgs(rig)


def test_repeated_success_is_only_warned(rig_factory):
    same = ("files_search", {"pattern": "nothing"})
    rig = rig_factory([tool_response(same), tool_response(same), tool_response(same), text_response("끝")])
    rig.kernel.handle("찾아줘")
    assert not any("실행하지 않음" in m for m in tool_msgs(rig))


def test_failure_signature_ignores_numbers_and_skips_transient():
    assert guards.failure_signature("1 failed in 0.12s") == guards.failure_signature("1 failed in 3.40s")
    assert guards.failure_signature("오류: 없음") != guards.failure_signature("오류: 권한")
    for text in ("시간 초과: 120초", "웹 서버에 연결하지 못함", "HTTP 503", "요청이 너무 많다는 응답"):
        assert guards.failure_signature(text) is None, text


def test_different_or_transient_failures_do_not_block():
    failed: dict = {}
    for text in ("가", "나", "가"):
        guards.note_result(failed, "k", ok=False, changed=False, text=text)
    assert not guards.is_blocked(failed, "k")
    for _ in range(3):
        guards.note_result(failed, "t", ok=False, changed=False, text="시간 초과")
    assert not guards.is_blocked(failed, "t")


def test_advance_problem():
    plan = Plan("g", ("a", "b", "c"), 1)
    ok = guards.advance_problem
    assert ok(plan, ["a", "b", "c"], 2, new_work=True) is None
    assert ok(plan, ["a", "b", "c"], 1, new_work=False) is None
    assert "한 단계씩" in ok(plan, ["a", "b", "c"], 3, new_work=True)
    assert "성공한 도구" in ok(plan, ["a", "b", "c"], 2, new_work=False)
    assert ok(plan, ["x", "y"], 2, new_work=True)  # 계획을 바꿔 써도 완료를 새로 주장하지 못한다
    assert ok(None, ["a", "b"], 2, new_work=True)


def enforce():
    return Config(_merge(DEFAULTS, {"plan": {"enforce_steps": True}}))


def plan(done, steps=("a", "b", "c", "d", "e")):
    return ("plan_set", {"goal": "g", "steps": list(steps), "completed_steps": done})


def look(n):
    return ("files_search", {"pattern": f"p{n}"})


def big_request():
    return "다음을 만들어줘:\n1. 첫 번째 문서\n2. 두 번째 문서\n3. 세 번째 문서\n4. 네 번째 문서"


def test_steps_advance_one_at_a_time_past_the_call_limit(rig_factory):
    steps = [tool_response(look(0)), tool_response(plan(0))]
    for n in range(1, 6):
        steps += [tool_response(look(n)), tool_response(plan(n))]
    steps.append(text_response("끝"))
    rig = rig_factory(steps, config=enforce())
    rig.kernel.handle(big_request())
    assert rig.kernel._session.plan.completed == 5, tool_msgs(rig)


def test_jump_is_refused_and_open_steps_return_the_answer_once(rig_factory):
    rig = rig_factory([tool_response(look(0)), tool_response(plan(0)), tool_response(plan(5)),
                       text_response("다 했습니다"), text_response("남은 단계는 못 했습니다")], config=enforce())
    rig.kernel.handle(big_request())
    assert rig.kernel._session.plan.completed == 0
    assert "한 단계씩" in tool_msgs(rig)[2]
    assert any(e["kind"] == "plan_steps_nudge" for e in rig.observer.rows("events"))
    assert "못 했습니다" in rig.sink.responses[0].text and len(rig.model.requests) == 5
    tail = rig.model.requests[-1].messages[-1]["content"]
    assert "지금 할 단계: a" in tail


def test_off_by_default(rig_factory):
    rig = rig_factory([tool_response(look(0)), tool_response(plan(0)), tool_response(plan(5)), text_response("끝")])
    rig.kernel.handle(big_request())
    assert rig.kernel._session.plan.completed == 5 and len(rig.model.requests) == 4
