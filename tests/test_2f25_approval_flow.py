"""2F-25: 원격 승인 카드 재알림, 응답 없음 구분, 대기 합계 사전 안내, 정지 문구."""

from __future__ import annotations

import threading
import time

import pytest

from fakes import FakeClock
from ohbuba.gateway.base import ApprovalReply
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities
from test_gateway import HIGH, FakeChannel, card_for

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)


def _remote_gateway(policy=None):
    clock = FakeClock()
    gw = Gateway(clock=clock, policy=policy or ApprovalPolicy())
    ch = FakeChannel()
    gw.connect("telegram", ch, security=HIGH, capabilities=Capabilities(approval_buttons=True), remote=True)
    gw._origin = "telegram"
    return gw, clock, ch


def _ask_in_thread(gw, results):
    t = threading.Thread(target=lambda: results.append(gw.ask(card_for())), daemon=True)
    t.start()
    return t


def _wait_for(pred, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def test_remote_card_is_reminded_twice_then_times_out_as_no_response():
    gw, clock, ch = _remote_gateway(ApprovalPolicy(remind_after_min=3))  # 기본값은 5분(2F-26). 두 번 알림을 보려고 3분으로
    out: list[bool] = []
    t = _ask_in_thread(gw, out)
    assert _wait_for(lambda: ch.views)
    clock.advance(181)
    assert _wait_for(lambda: len([x for x in ch.texts("progress") if x and "응답을 기다립니다" in x]) == 1)
    clock.advance(180)
    assert _wait_for(lambda: len([x for x in ch.texts("progress") if x and "응답을 기다립니다" in x]) == 2)
    clock.advance(30)  # 세 번째는 보내지 않는다
    time.sleep(0.3)
    assert len([x for x in ch.texts("progress") if x and "응답을 기다립니다" in x]) == 2
    clock.advance(600)  # 카드 만료(15분, 2F-28)
    t.join(3)
    assert out == [False] and gw.last_outcome == "expired"


def test_local_card_is_not_reminded():
    gw = Gateway(clock=FakeClock(), policy=ApprovalPolicy())
    ch = FakeChannel()
    gw.connect("web", ch, security=HIGH, capabilities=Capabilities(approval_buttons=True), remote=False)
    gw._origin = "web"
    out: list[bool] = []
    t = _ask_in_thread(gw, out)
    assert _wait_for(lambda: ch.views)
    gw._clock.advance(400)
    time.sleep(0.3)
    assert not [x for x in ch.texts("progress") if x and "응답을 기다립니다" in x]
    gw.respond("web", ApprovalReply(ch.views[0].card_id, True, "u1"))
    t.join(3)


def test_warns_once_when_task_wait_reaches_twenty_minutes():
    gw, clock, ch = _remote_gateway(ApprovalPolicy(card_ttl_min=60, remind_after_min=0))
    gw.begin_task()
    out: list[bool] = []
    t = _ask_in_thread(gw, out)
    assert _wait_for(lambda: ch.views)
    clock.advance(21 * 60)
    gw.respond("telegram", ApprovalReply(ch.views[0].card_id, True, "u1"))
    t.join(3)
    notes = [x for x in ch.texts("progress") if x and "승인 대기 합계" in x]
    assert len(notes) == 1 and "30분" in notes[0]


def test_stop_report_for_approval_limit_tells_how_to_continue():
    from ohbuba.kernel import contract_hooks

    src = open(contract_hooks.__file__, encoding="utf-8").read()
    assert 'ending.run_status == "approval_limit"' in src and "다시 시작하려면" in src
