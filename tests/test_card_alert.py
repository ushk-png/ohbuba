"""답 없는 승인 카드 알림: 한 번만, 카드 내용 없이, 승인 방식은 그대로."""

from __future__ import annotations

import threading
import time

from fakes import FakeClock
from ohbuba.gateway.base import ApprovalReply
from ohbuba.gateway.cards import ApprovalPolicy, CardState
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities
from ohbuba.gateway.web.adapter import WebAdapter
from test_gateway import HIGH, LOW, FakeChannel, card_for, msg

SECRET = "rm -rf secret-plans.txt"


class Screen(FakeChannel):
    def __init__(self) -> None:
        super().__init__()
        self.alerts: list[str] = []

    def alert_approval(self, card_id):
        self.alerts.append(card_id)


class Phone(FakeChannel):
    own_only = True


def wait_for(check, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


def start(policy=None, origin="web"):
    clock = FakeClock()
    gw = Gateway(clock=clock, policy=policy or ApprovalPolicy())
    web, phone = Screen(), Phone()
    caps = Capabilities(approval_buttons=True)
    gw.connect("web", web, security=HIGH, capabilities=caps)
    gw.connect("telegram", phone, security=LOW, capabilities=caps, remote=True)
    gw.submit(msg(origin))
    out: list[bool] = []
    card = card_for(args={"command": SECRET})
    card.title = card.command_text = SECRET
    card.decided = True  # 게이트가 띄운 카드처럼

    thread = threading.Thread(target=gw.run_pending, args=(lambda _: out.append(gw.ask(card)),), daemon=True)
    thread.start()
    shown = web if origin == "web" else phone
    assert wait_for(lambda: shown.views)
    return gw, clock, web, phone, thread, out


def phone_texts(phone):
    return [t for t in phone.texts("progress") if t and "승인 카드" in t]


def finish(gw, shown, thread, approved=True, channel="web"):
    gw.respond(channel, ApprovalReply(shown.views[0].card_id, approved, "u1"))
    thread.join(3)


def test_alerts_once_after_delay_without_card_contents():
    gw, clock, web, phone, thread, out = start()
    clock.advance(89)
    time.sleep(0.5)
    assert web.alerts == [] and phone_texts(phone) == []
    clock.advance(2)
    assert wait_for(lambda: web.alerts and phone_texts(phone))
    assert "secret" not in phone_texts(phone)[0] and "rm " not in phone_texts(phone)[0]
    record = gw.broker.get(web.views[0].card_id)
    assert record.state is CardState.PENDING and record.expires - record.created == 900  # 카드는 그대로
    clock.advance(400)
    time.sleep(0.5)
    assert len(web.alerts) == 1 and len(phone_texts(phone)) == 1
    finish(gw, web, thread)
    assert out == [True]


def test_no_alert_when_answered_in_time():
    gw, clock, web, phone, thread, out = start()
    finish(gw, web, thread, approved=False)
    clock.advance(200)
    time.sleep(0.3)
    assert web.alerts == [] and phone_texts(phone) == [] and out == [False]


def test_zero_turns_it_off():
    gw, clock, web, phone, thread, _ = start(ApprovalPolicy(alert_after_sec=0))
    clock.advance(600)
    time.sleep(0.5)
    assert web.alerts == [] and phone_texts(phone) == []
    finish(gw, web, thread)


def test_phone_that_already_has_the_card_gets_no_extra_text():
    gw, clock, web, phone, thread, _ = start(ApprovalPolicy(remind_after_min=0), origin="telegram")
    clock.advance(100)
    time.sleep(0.5)
    assert phone_texts(phone) == []
    finish(gw, phone, thread, channel="telegram")


def test_web_adapter_marks_only_the_pending_card():
    web = WebAdapter()
    seq = web._emit("item", {"type": "card", "card_id": "c1", "state": "pending"})
    web.alert_approval("other")
    assert "alerted" not in web._items[seq]
    web.alert_approval("c1")
    assert web._items[seq]["alerted"] is True and web._items[seq]["state"] == "pending"
