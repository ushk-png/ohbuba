"""2F-1 신뢰성·보안 소수정(지시서 Rev 2.17): 항목마다 시험 하나(A1~A9). 가짜 모델과 격리 환경만 쓴다."""

from __future__ import annotations

import argparse
import io
import re
import threading
import time

import pytest

from fakes import FakeClock, make_rig
from ohbuba.channel_commands import channel_commands
from ohbuba.config import load_config
from ohbuba.gateway.base import ChannelAdapter
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.events import PROGRESS, USER_MESSAGE, Event
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities, SecurityDecl
from ohbuba.gateway.web.run import run_web
from ohbuba.safety import secrets as secrets_mod

LOCAL = SecurityDecl("high", "low", True)
SECRET = "s3cr3t-" + "Zq8Wn2Lp" * 3  # 가림 목록에 등록하는 가짜 비밀(실제 값 아님)


def wait_for(check, what, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"시간 안에 일어나지 않음: {what}")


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


# ------------------------------------------------------------------ A2 예외 격리
def test_a2_handler_exception_fails_only_that_task_and_web_loop_keeps_running(tmp_path, monkeypatch):
    secrets_mod.add_known(SECRET)
    config = load_config()
    gw = Gateway(policy=config.approval_policy())
    rig = make_rig(tmp_path, [], config=config, approver=gw)
    queued_next = threading.Event()
    seen: list[str] = []

    def fake_command(text, *args, **kwargs):  # 커널 처리의 try 밖(명령 처리)에서 난 예외를 흉내 낸다
        seen.append(text)
        if text == "/boom":
            queued_next.wait(5)
            raise ValueError(f"고장 {SECRET}")
        return "다음 작업 처리됨"

    monkeypatch.setattr("ohbuba.gateway.web.run.handle_command", fake_command)
    out, err, stop = io.StringIO(), io.StringIO(), threading.Event()
    ns = argparse.Namespace(lan=False, port=0, config=None, config_sub=None)
    thread = threading.Thread(target=lambda: run_web(ns, config, gw, rig.kernel, rig.observer, rig.audit, rig.session,
                                                     out, err, until=stop), daemon=True)
    thread.start()
    try:
        wait_for(lambda: re.search(r"웹 화면이 켜졌습니다", out.getvalue()), "웹 화면 시작")
        web = gw._adapters["web"]
        assert gw.submit(Event(USER_MESSAGE, "s", "web", "web-local", {"text": "/boom"})) == "run"
        wait_for(lambda: seen, "첫 작업 시작")
        assert gw.submit(Event(USER_MESSAGE, "s", "web", "web-local", {"text": "/after"})) == "queued"
        queued_next.set()

        def texts():
            return [str(i.get("text", "")) for i in web.history(local=True)["items"]]

        wait_for(lambda: "다음 작업 처리됨" in texts(), "다음 대기 작업 실행")
        assert thread.is_alive()  # 서버가 계속 동작한다
        assert any("내부 오류로 이 작업을 끝냈습니다" in t for t in texts())
        assert gw.queue.running is None and gw.queue.waiting() == 0  # '실행 중'이 남지 않는다
        assert "ValueError" in err.getvalue() and SECRET not in err.getvalue()  # 로그에는 가린 내용만
    finally:
        stop.set()
        queued_next.set()
        thread.join(10)
        secrets_mod.clear_known()

    gw2, _ = gateway_with_channel()  # KeyboardInterrupt(재시작·종료)는 지금처럼 위로 올라가 끝낸다
    gw2.submit(msg("x"))
    with pytest.raises(KeyboardInterrupt):
        gw2.run_pending(lambda task: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert gw2.queue.running is None
