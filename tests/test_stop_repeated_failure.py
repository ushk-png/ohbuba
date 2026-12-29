"""같은 도구를 같은 인자로 부른 호출이 연속 10번 실패하면 그 실행을 멈춘다(사용자 결정 2026-12-29)."""
from __future__ import annotations

import pytest

from fakes import make_rig
from ohbuba.gateway.events import USER_MESSAGE, Event
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities, SecurityDecl
from ohbuba.models.fake import text_response, tool_response
from test_2b2_unattended import run_once
from test_2f1_reliability import Channel

BAD = ("files_read", {"path": "없는파일.txt"})
OTHER = ("files_read", {"path": "다른없는파일.txt"})
STOPPED = "10번 연속 실패"


def calls(n, call=BAD):
    return [tool_response(call) for _ in range(n)]


def ask(rig, text):
    rig.kernel.handle(text)
    return rig.sink.responses[-1]


def test_nine_failures_go_on(tmp_path):
    rig = make_rig(tmp_path, [*calls(9), text_response("못 찾았습니다")])
    response = ask(rig, "읽어 줘")
    assert response.outcome == "answer" and len(rig.model.requests) == 10


def test_the_tenth_failure_stops_and_says_what_why_and_how_to_go_on(tmp_path):
    rig = make_rig(tmp_path, [*calls(10), text_response("여기까지 오면 안 된다"), text_response("이어서 했습니다")])
    response = ask(rig, "읽어 줘")
    assert response.outcome == "error" and len(rig.model.requests) == 10
    text = response.text
    assert STOPPED in text and "files_read" in text and "없는파일.txt" in text and "이어" in text
    assert "파일을 찾을 수 없음" in text and "/재개" not in text  # 차단 글이 아니라 실제 까닭, 쓸 수 있는 방법만
    assert ask(rig, "계속해 줘").outcome == "answer"  # 대화는 그대로 이어진다


@pytest.mark.parametrize("between", [("files_read", {"path": "a.txt"}), OTHER])
def test_a_success_or_another_call_starts_the_count_again(tmp_path, between):
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "a.txt").write_text("a\n")
    rig = make_rig(tmp_path, [*calls(9), tool_response(between), *calls(9), text_response("끝")])
    assert ask(rig, "읽어 줘").outcome == "answer"


def test_calls_in_one_answer_are_counted_and_the_rest_are_not_run(tmp_path):
    rig = make_rig(tmp_path, [tool_response(*[BAD] * 12), text_response("이어서")])
    assert ask(rig, "읽어 줘").outcome == "error"
    results = [m for m in rig.session.conversation if m.get("role") == "tool"]
    assert len(results) == 12 and sum("반복돼 멈췄습니다" in m["content"] for m in results) == 2


def test_broken_arguments_count_too(tmp_path):
    rig = make_rig(tmp_path, [*calls(10, ("files_read", {"nope": 1})), text_response("x")])
    assert ask(rig, "읽어 줘").outcome == "error"


@pytest.mark.parametrize("name", ["cli", "web", "telegram"])
def test_every_channel_gets_the_stop_message(tmp_path, name):
    gateway, channel = Gateway(), Channel()
    gateway.connect(name, channel, security=SecurityDecl("high", "low", True), capabilities=Capabilities())
    rig = make_rig(tmp_path, [*calls(10), text_response("x")], approver=gateway)
    rig.kernel._sink = gateway
    gateway.submit(Event(USER_MESSAGE, gateway.session_id, name, "local", {"text": "읽어 줘"}))
    gateway.run_pending(lambda task: rig.kernel.handle(task.text))
    assert any(STOPPED in str(e.payload.get("text")) for e in channel.sent)


def test_a_scheduled_run_stops_too(tmp_path):
    status, record, model, _ = run_once(tmp_path, [*calls(10), text_response("x")])
    assert status == "error" and len(model.requests) == 10
    assert STOPPED in str(record)
