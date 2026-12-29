"""웹은 먼저 켜고, 끝나지 않은 이전 행동은 그 뒤에 카드로 묻는다(병행 시험 H-3)."""
from __future__ import annotations

import argparse
import io
import json
import threading
import time

import pytest

from fakes import FakeClock, make_rig
from ohbuba.config import load_config, ohbuba_home
from ohbuba.gateway.base import ApprovalReply
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.web.run import run_web
from ohbuba.safety.approval import action_hash
from ohbuba.safety.audit import AuditLog


def wait_for(check, what, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"시간 안에 일어나지 않음: {what}")


@pytest.mark.serial  # 웹 화면이 8초 안에 켜져야 한다
def test_the_web_opens_first_and_then_asks_about_the_unfinished_action(tmp_path):
    config = load_config()
    gw = Gateway(policy=config.approval_policy())
    rig = make_rig(tmp_path, [], config=config, approver=gw)
    args = {"command": "touch should-not-run"}
    old = AuditLog(ohbuba_home() / "state.db", "before-restart", FakeClock())
    intent = old.begin_intent(run_id=None, tool="shell_run", args=json.dumps(args), action_hash=action_hash("shell_run", args))
    old.close()
    out, err, stop = io.StringIO(), io.StringIO(), threading.Event()
    ns = argparse.Namespace(lan=False, port=0, config=None, config_sub=None)
    thread = threading.Thread(target=lambda: run_web(ns, config, gw, rig.kernel, rig.observer, rig.audit, rig.session,
                                                     out, err, until=stop), daemon=True)
    thread.start()
    try:
        wait_for(lambda: "끝내려면" in out.getvalue(), "웹 화면 시작")
        web = wait_for(lambda: gw._adapters.get("web"), "웹 채널")
        card = wait_for(web.pending_cards, "웹에 뜬 복구 카드")[0]
        gw.respond("web", ApprovalReply(card["card_id"], False, user_id="web-local"))
        wait_for(lambda: rig.audit.intent_status(intent) == "declined", "거절 기록")
        wait_for(lambda: any("다시 실행하지 않았습니다" in str(i.get("text", "")) for i in web.history(local=True)["items"]),
                 "알림")
    finally:
        stop.set()
        thread.join(10)
