"""텔레그램 전용 대화: 폰에는 폰에서 시킨 작업의 진행·카드·안내만 간다(가짜 모델, 가짜 Bot API, 진짜 웹 서버)."""

from __future__ import annotations

import json

from ohbuba import config_store
from ohbuba.models.fake import text_response, tool_response
from test_integration import USER, answered, card_buttons, stack_factory, wait_for  # noqa: F401

PUSH_CARD = "git push ohbuba-test-no-remote main"  # 중위험까지 확인에서 카드(원격이 없어 실패만 한다)
INSTALL = "pip install ohbuba-test-nonexistent-package"  # 중위험까지 확인에서 카드가 뜨는 행동(시험에서는 거절한다)
PHONE_CARD = "ssh ohbuba-test.invalid ls"  # 폰(고위험만 확인)에서도 카드가 뜨는 행동


def phone_calls(s):
    """폰 화면에 글이나 버튼을 남기는 호출(받기·입력 중 표시는 뺀다)."""
    return [(method, params) for method, params in list(s.fake.calls)
            if method in ("sendMessage", "editMessageText", "editMessageReplyMarkup", "sendDocument")]


def quiet(s):
    """폰으로 가는 호출이 늘지 않을 때까지(연결 안내 등이 끝난 뒤의 기준선)."""
    return len(phone_calls(s))


def test_web_work_sends_nothing_to_the_phone(stack_factory):  # noqa: F811
    s = stack_factory([tool_response(("shell_run", {"command": PUSH_CARD})), text_response("웹 작업 끝")])
    s.gateway.approval_mode = "medium_up"  # 카드가 뜨게
    before = quiet(s)
    s.web_say("웹에서 시키는 일")
    cards = wait_for(lambda: s.state()["pending_cards"], "웹에 카드")
    assert json.loads(s.req("POST", "/approve", {"card_id": cards[0]["card_id"], "approved": True})[1])["result"] == "approved"
    wait_for(lambda: answered(s, "웹 작업 끝"), "웹 응답")
    s.stop.wait(0.5)  # 뒤늦게 가는 것이 없는지
    assert phone_calls(s)[before:] == []


def test_phone_work_gets_progress_card_and_answer(stack_factory):  # noqa: F811
    s = stack_factory([tool_response(("shell_run", {"command": PHONE_CARD})), text_response("폰 작업 끝")])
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


def chats(s):
    items = json.loads(s.req("GET", "/api/conversations")[1])["items"]
    return {tuple(sorted(i["channels"])): i for i in items}


def texts_of(request):
    return " ".join(str(m.get("content")) for m in request.messages)


def test_phone_has_its_own_conversation_and_new_leaves_the_computers_alone(stack_factory):  # noqa: F811
    s = stack_factory([text_response("웹 답"), text_response("폰 답"), text_response("새 폰 답"), text_response("웹 둘째 답")])
    s.gateway.approval_mode = "medium_up"
    s.web_say("웹비밀낱말 질문")
    wait_for(lambda: answered(s, "웹 답"), "웹 응답")
    web_cid = s.kernel.conversation_id
    s.tg_say("폰낱말 질문")
    wait_for(lambda: any("폰 답" in t for t in s.tg_texts()), "폰 응답")
    assert "웹비밀낱말" not in texts_of(s.model.requests[1])  # 폰 대화에는 컴퓨터 대화가 들어가지 않는다
    assert s.kernel.conversation_id == web_cid  # 컴퓨터 화면이 보는 대화는 그대로
    listed = chats(s)
    assert ("web",) in listed and ("telegram",) in listed  # 컴퓨터 기록에 channel=telegram으로 나온다
    phone_cid = listed[("telegram",)]["id"]
    s.tg_say("/new")
    wait_for(lambda: any("대화를 비웠습니다" in t for t in s.tg_texts()), "새 폰 대화")
    assert s.kernel.conversation_id == web_cid and s.gateway.approval_mode == "medium_up"
    s.tg_say("두 번째 폰 질문")
    wait_for(lambda: any("새 폰 답" in t for t in s.tg_texts()), "새 폰 응답")
    assert "폰낱말" not in texts_of(s.model.requests[2])
    s.web_say("웹 이어서")
    wait_for(lambda: answered(s, "웹 둘째 답"), "웹 둘째 응답")
    assert "웹비밀낱말" in texts_of(s.model.requests[3]) and "폰낱말" not in texts_of(s.model.requests[3])
    # 컴퓨터에서 폰 대화를 이어갈 수 있다
    wait_for(lambda: s.gateway.queue.running is None, "작업 끝")
    body = json.loads(s.req("POST", "/api/conversations", {"op": "continue", "id": phone_cid})[1])
    assert s.kernel.conversation_id == phone_cid, body


def test_computer_new_conversation_while_viewing_the_phone_one_leaves_it_to_the_phone(stack_factory):  # noqa: F811
    s = stack_factory([text_response("폰 답"), text_response("폰 둘째 답")])
    s.tg_say("폰낱말 질문")
    wait_for(lambda: any("폰 답" in t for t in s.tg_texts()), "폰 응답")
    wait_for(lambda: s.gateway.queue.running is None, "작업 끝")
    phone = s.kernel.channel_contexts["telegram"]
    phone_cid = phone.session.conversation_id
    s.kernel.continue_conversation(phone_cid)  # 컴퓨터가 폰 대화를 본다
    fresh = s.kernel.new_conversation()  # 컴퓨터에서 [새 대화]
    assert phone.session.conversation_id == phone_cid and s.kernel.conversation_id == fresh != phone_cid
    s.tg_say("이어서")
    wait_for(lambda: any("폰 둘째 답" in t for t in s.tg_texts()), "폰 둘째 응답")
    assert "폰낱말" in texts_of(s.model.requests[1])


def test_phone_message_waits_while_the_computer_works_and_phone_stop_stops_it(stack_factory):  # noqa: F811
    s = stack_factory([tool_response(("shell_run", {"command": PUSH_CARD})), text_response("폰 차례 답"), text_response("남는 답")])
    s.gateway.approval_mode = s.gateway.approval_default = "medium_up"
    s.web_say("웹에서 오래 걸리는 일")
    wait_for(lambda: s.state()["pending_cards"], "웹에 카드")
    before = len(phone_calls(s))
    s.tg_say("/stop")
    wait_for(lambda: s.gateway.queue.running is None, "폰의 /stop이 컴퓨터 작업을 멈춤")
    wait_for(lambda: any("컴퓨터에서 시킨 작업" in t for t in s.tg_texts()), "멈춤 안내")
    assert not any("웹에서 오래" in str(p.get("text", "")) for _, p in phone_calls(s)[before:])


def test_with_two_slots_the_phone_answers_while_the_computer_waits_for_approval(stack_factory):  # noqa: F811
    config_store.update({"limits.max_concurrent_conversations": 2})
    s = stack_factory([tool_response(("shell_run", {"command": INSTALL})), text_response("폰 동시 답"), text_response("웹 마저 답")])
    s.gateway.approval_mode = s.gateway.approval_default = "medium_up"
    s.web_say("웹에서 카드가 뜨는 일")
    cards = wait_for(lambda: s.state()["pending_cards"], "웹에 카드")
    before = len(phone_calls(s))
    s.tg_say("폰 질문")
    wait_for(lambda: any("폰 동시 답" in t for t in s.tg_texts()), "컴퓨터가 승인을 기다리는 동안 폰 응답")
    assert s.state()["pending_cards"]
    assert card_buttons(s) is None and before < len(phone_calls(s))  # 폰에는 컴퓨터의 카드가 없다
    s.req("POST", "/approve", {"card_id": cards[0]["card_id"], "approved": False})
    wait_for(lambda: answered(s, "웹 마저 답"), "웹 작업 마저")
    assert not any("웹 마저 답" in t for t in s.tg_texts())


def test_deleting_the_phone_conversation_on_the_computer_starts_a_new_one_for_the_phone(stack_factory):  # noqa: F811
    s = stack_factory([text_response("폰 답"), text_response("다시 답")])
    s.tg_say("첫 질문")
    wait_for(lambda: any("폰 답" in t for t in s.tg_texts()), "폰 응답")
    wait_for(lambda: s.gateway.queue.running is None, "작업 끝")
    old = chats(s)[("telegram",)]["id"]
    web_cid = s.kernel.conversation_id
    s.req("POST", "/api/conversations", {"op": "delete", "id": old})
    assert s.kernel.conversation_id == web_cid and s.kernel.channel_contexts["telegram"].session.conversation_id != old
    s.tg_say("두 번째")
    wait_for(lambda: any("다시 답" in t for t in s.tg_texts()), "지운 뒤 폰 응답")
    assert chats(s)[("telegram",)]["id"] != old


def test_phone_cannot_answer_a_card_it_was_never_sent(stack_factory):  # noqa: F811
    s = stack_factory([tool_response(("shell_run", {"command": INSTALL})), text_response("웹 끝")])
    s.gateway.approval_mode = "medium_up"
    s.web_say("웹에서 카드가 뜨는 일")
    cards = wait_for(lambda: s.state()["pending_cards"], "웹에 카드")
    s.fake.push_callback(USER, "a:" + cards[0]["card_id"])
    wait_for(lambda: s.fake.of("answerCallbackQuery"), "폰 버튼 응답")
    assert "알 수 없는 카드" in s.fake.of("answerCallbackQuery")[-1]["text"] and s.state()["pending_cards"]
    s.req("POST", "/approve", {"card_id": cards[0]["card_id"], "approved": False})
    wait_for(lambda: answered(s, "웹 끝"), "웹 마저")
