"""2F-1 신뢰성·보안 소수정(지시서 Rev 2.17): 항목마다 시험 하나(A1~A9). 가짜 모델과 격리 환경만 쓴다."""

from __future__ import annotations

from fakes import FakeClock
from ohbuba.channel_commands import channel_commands
from ohbuba.gateway.base import ChannelAdapter
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.events import PROGRESS, USER_MESSAGE, Event
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities, SecurityDecl

LOCAL = SecurityDecl("high", "low", True)


class Channel(ChannelAdapter):
    def __init__(self) -> None:
        self.sent: list[Event] = []

    def send(self, event: Event) -> None:
        self.sent.append(event)

    def present_approval(self, view):
        return None

    def close_approval(self, card_id, outcome):
        pass

    def notices(self) -> list[str]:
        return [str(e.payload.get("text")) for e in self.sent if e.kind == PROGRESS]


def gateway_with_channel() -> tuple[Gateway, Channel]:
    gw = Gateway(clock=FakeClock(), policy=ApprovalPolicy())
    ch = Channel()
    gw.connect("a", ch, security=LOCAL, capabilities=Capabilities(approval_buttons=True))
    return gw, ch


def msg(text: str) -> Event:
    return Event(USER_MESSAGE, "s", "a", "u1", {"text": text})


# ------------------------------------------------------------------ A1 /중지가 대기 메시지를 비운다
def test_a1_stop_cancels_waiting_messages_and_later_message_still_runs():
    gw, ch = gateway_with_channel()
    stop = next(c for c in channel_commands(gw, kernel=None) if c.name == "중지")
    ran: list[tuple[str, bool]] = []

    def handler(task) -> None:
        if task.text == "a":
            assert gw.submit(msg("b")) == "queued" and gw.submit(msg("c")) == "queued"
            stop("", channel="a", user_id="u1")
            assert gw.stop_requested is True  # 커널은 다음 호출 전에 이 표시를 보고 a를 멈춘다
            assert gw.submit(msg("d")) in ("queued", "run")  # 중지 뒤에 온 메시지는 지우지 않는다
        ran.append((task.text, gw.stop_requested))

    assert gw.submit(msg("a")) == "run"
    gw.run_pending(handler)
    assert [t for t, _ in ran] == ["a", "d"]  # b, c는 실행되지 않는다
    assert dict(ran)["d"] is False  # 중지가 d까지 새어 나가지 않는다
    assert any("대기 중이던 2개를 취소했습니다" in n for n in ch.notices())
    assert gw.queue.running is None and gw.queue.waiting() == 0
