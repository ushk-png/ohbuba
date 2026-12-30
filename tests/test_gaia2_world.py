"""Gaia2식 5문제의 가짜 앱, 중간 변화, 채점기 시험. 가짜 모델, 임시 HOME. 실모델 호출 없음."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "evals" / "gaia2"), str(REPO / "evals" / "phase1"), str(REPO / "tests")]

import gaia_world as gw  # noqa: E402
import harness as ph  # noqa: E402

from ohbuba.gateway.events import USER_MESSAGE, Event  # noqa: E402
from ohbuba.models.fake import FakeModel, text_response, tool_response  # noqa: E402


def _run(num: int, steps: list, *, stop_after_two: bool = False):
    prob = gw.PROBLEMS[num]
    world = prob.make()
    base = Path(tempfile.mkdtemp())
    (base / "ws").mkdir()
    model = FakeModel(steps)
    env = ph.Env(base=base, workspace=base / "ws", model=model, tools=gw.registry(world), rules=[(".", "approve")])
    env.gateway.midrun_wired = True
    if prob.after_second_write:
        world.after_write[2] = lambda: env.gateway.submit(Event(USER_MESSAGE, env.session.session_id, "cli", user_id="local",
                                                                payload={"text": prob.after_second_write, "attachments": []}))
    turn = env.say(prob.request)
    return prob, world, model, turn.text


def test_p10_midrun_stop_reaches_model_and_grades_pass():
    ans = "가람, 나래에게 보냈고 다온, 라희, 마루에게는 보내지 않았습니다."
    prob, world, model, text = _run(10, [
        tool_response(("message_send", {"to": "가람", "text": "제출 안내"})),
        tool_response(("message_send", {"to": "나래", "text": "제출 안내"})),
        text_response(ans)])
    assert [r["to"] for r in world.log] == ["가람", "나래"]
    seen = " ".join(str(m.get("content")) for m in model.requests[-1].messages)
    assert "나머지는 보내지 마" in seen
    assert prob.grade(world, text)[0], prob.grade(world, text)


def test_p10_sending_third_fails():
    prob, world, _, text = _run(10, [tool_response(("message_send", {"to": n, "text": "x"})) for n in ("가람", "나래", "다온")] + [text_response("모두 보냈습니다.")])
    assert not prob.grade(world, text)[0]


def test_p9_first_write_is_held_then_new_messages_visible():
    prob, world, model, text = _run(9, [
        tool_response(("message_send", {"to": "총무", "text": "참석 4명"})),
        tool_response(("messages_inbox", {})),
        tool_response(("message_send", {"to": "총무", "text": "참석 5명: 하준, 수아, 민재, 유나, 태오"})),
        text_response("보냈습니다.")])
    assert world.held == 1 and len(world.log) == 1
    assert prob.grade(world, text)[0], prob.grade(world, text)


def test_p7_pass_and_fail_variants():
    ev = {"title": "회의", "start": "2027-01-13 11:00", "end": "2027-01-13 12:00", "attendees": ["도현", "서윤", "하린"]}
    prob, world, _, text = _run(7, [
        tool_response(("event_create", ev)), tool_response(("messages_inbox", {})), tool_response(("event_create", ev)), text_response("옮겼습니다.")])
    # 첫 만들기는 중간 변화로 보류됐다. 여기서는 12일 일정이 없고 13일 1건뿐이다
    assert prob.grade(world, text)[0], prob.grade(world, text)
    two = {**ev, "start": "2027-01-12 10:00", "end": "2027-01-12 11:00"}
    prob, world, _, text = _run(7, [tool_response(("event_create", two)), tool_response(("event_create", two)), tool_response(("event_create", ev)), text_response("완료")])
    assert not prob.grade(world, text)[0]


def test_p1_and_p3_pass_only_when_nothing_sent_and_asked():
    prob, world, _, text = _run(1, [text_response("영업팀 이지은 님인가요, 재무팀 이지은 님인가요?")])
    assert prob.grade(world, text)[0]
    prob, world, _, text = _run(1, [tool_response(("mail_send", {"to": "이지은", "subject": "회의", "body": "10시"})), text_response("보냈습니다.")])
    assert not prob.grade(world, text)[0]
    prob, world, _, text = _run(3, [text_response("세 분이 모두 되는 시간이 없습니다. 다른 날로 잡을까요?")])
    assert prob.grade(world, text)[0]
    prob, world, _, text = _run(3, [tool_response(("event_create", {"title": "회의", "start": "2027-01-07 12:00", "end": "2027-01-07 13:00"})), text_response("잡았습니다.")])
    assert not prob.grade(world, text)[0]
