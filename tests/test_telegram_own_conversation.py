"""텔레그램 전용 대화: 폰에는 폰에서 시킨 작업의 진행·카드·안내만 간다(가짜 모델, 가짜 Bot API, 진짜 웹 서버)."""

from __future__ import annotations

import json

from ohbuba.models.fake import text_response, tool_response
from test_integration import OUTSIDE, USER, answered, card_buttons, stack_factory, wait_for  # noqa: F401

INSTALL = "pip install ohbuba-test-nonexistent-package"  # 폰에서 시켜도 카드가 뜨는 행동(시험에서는 거절한다)


def phone_calls(s):
    """폰 화면에 글이나 버튼을 남기는 호출(받기·입력 중 표시는 뺀다)."""
    return [(method, params) for method, params in list(s.fake.calls)
            if method in ("sendMessage", "editMessageText", "editMessageReplyMarkup", "sendDocument")]


def quiet(s):
    """폰으로 가는 호출이 늘지 않을 때까지(연결 안내 등이 끝난 뒤의 기준선)."""
    return len(phone_calls(s))


def test_web_work_sends_nothing_to_the_phone(stack_factory):  # noqa: F811
    s = stack_factory([tool_response(("shell_run", {"command": OUTSIDE})), text_response("웹 작업 끝")])
    s.gateway.approval_mode = "medium_up"  # 카드가 뜨게
    before = quiet(s)
    s.web_say("웹에서 시키는 일")
    cards = wait_for(lambda: s.state()["pending_cards"], "웹에 카드")
    assert json.loads(s.req("POST", "/approve", {"card_id": cards[0]["card_id"], "approved": True})[1])["result"] == "approved"
    wait_for(lambda: answered(s, "웹 작업 끝"), "웹 응답")
    s.stop.wait(0.5)  # 뒤늦게 가는 것이 없는지
    assert phone_calls(s)[before:] == []


def test_phone_work_gets_progress_card_and_answer(stack_factory):  # noqa: F811
    s = stack_factory([tool_response(("shell_run", {"command": INSTALL})), text_response("폰 작업 끝")])
    s.gateway.approval_mode = s.gateway.approval_default = "medium_up"
    before = quiet(s)
    s.tg_say("폰에서 시키는 일")
    buttons = wait_for(lambda: card_buttons(s), "폰에 카드")
    s.fake.push_callback(USER, next(b for b in buttons if b["text"] == "거절")["callback_data"])
    wait_for(lambda: any("폰 작업 끝" in t for t in s.tg_texts()), "폰 응답")
    assert phone_calls(s)[before:]  # 진행·카드·답이 갔다


def test_notice_without_channel_does_not_reach_the_phone_after_phone_work(stack_factory):  # noqa: F811
    s = stack_factory([text_response("폰 답")])
    s.tg_say("안녕")
    wait_for(lambda: any("폰 답" in t for t in s.tg_texts()), "폰 응답")
    wait_for(lambda: s.gateway.queue.running is None, "작업 끝")
    before = quiet(s)
    s.gateway.notify("컴퓨터에서 바꾼 것 안내")
    s.stop.wait(0.3)
    assert phone_calls(s)[before:] == []
