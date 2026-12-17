"""2F-3: 사용량 정확도. 사용량이 없는 응답은 '알 수 없음'으로 구분하고(C1), 실패한 시도도 장부에 한 줄 남긴다(C2).

가짜 모델과 임시 OHBUBA_HOME(conftest)만 쓴다. 실제 모델·실제 state.db는 쓰지 않는다.
"""

from __future__ import annotations

import argparse
import io
import re
import sqlite3
import threading
import time
from pathlib import Path

from fakes import FakeClock, make_rig
from ohbuba.channel_commands import channel_commands
from ohbuba.commands import handle_command
from ohbuba.config import load_config
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.web.run import run_web
from ohbuba.models.base import ModelResponse, Usage
from ohbuba.models.fake import text_response
from ohbuba.pricing import call_cost_usd

NOTE = "미집계 3회(한도 집계가 적게 나올 수 있음)"
APP_JS = Path(__file__).resolve().parents[1] / "src" / "ohbuba" / "gateway" / "web" / "static" / "app.js"


def no_usage(text: str) -> ModelResponse:
    """공급자가 사용량을 보고하지 않은 응답(usage가 비어 있음)."""
    return ModelResponse(text=text, usage=Usage(), finish_reason="stop")


def wait_for(check, what, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"시간 안에 일어나지 않음: {what}")


def web_state(config, gw, rig) -> dict:
    """웹 서버를 띄워 설정 패널이 읽는 /api/state 값을 얻는다(웹 어댑터의 state_fn)."""
    out, err, stop = io.StringIO(), io.StringIO(), threading.Event()
    ns = argparse.Namespace(lan=False, port=0, config=None, config_sub=None)
    thread = threading.Thread(target=lambda: run_web(ns, config, gw, rig.kernel, rig.observer, rig.audit,
                                                     rig.session, out, err, until=stop), daemon=True)
    thread.start()
    try:
        wait_for(lambda: re.search(r"웹 화면이 켜졌습니다", out.getvalue()), "웹 화면 시작")
        return gw._adapters["web"].state_fn()
    finally:
        stop.set()
        thread.join(10)


def status_command_texts(rig, gw) -> list[str]:
    """`/상태`의 두 경로: CLI·웹 명령 처리기와 채널 명령(Telegram 등)."""
    channel = next(c for c in channel_commands(gw, rig.kernel) if c.name == "상태")
    return [handle_command("/상태", rig.kernel, rig.observer), channel("", channel="telegram")]


# ------------------------------------------------------------------ C1 알 수 없음 구분과 미집계 표시
def test_c1_unknown_usage_is_kept_apart_and_uncounted_is_shown_in_three_places(tmp_path):
    config = load_config()
    gw = Gateway(policy=config.approval_policy())
    rig = make_rig(tmp_path, [no_usage("하나"), no_usage("둘"), text_response("셋"), text_response("넷")],
                   config=config, approver=gw, clock=FakeClock())
    for text in ("하나", "둘", "셋"):
        rig.kernel.handle(text)

    db = rig.observer._db
    real = db.execute

    def broken(sql, params=()):  # 네 번째 호출의 기록만 DB 쓰기 오류를 낸다(2F-1 A6의 기록 실패)
        if sql.lstrip().startswith("INSERT INTO calls"):
            raise sqlite3.OperationalError("disk I/O error")
        return real(sql, params)

    db.execute = broken
    rig.kernel.handle("넷")
    db.execute = real
    assert rig.sink.responses[-1].outcome == "answer"  # 기록 실패는 요청을 죽이지 않는다(기존 동작)

    rows = rig.observer.rows("calls")
    assert len(rows) == 3
    unknown = [r for r in rows if r["usage_known"] == 0]
    known = [r for r in rows if r["usage_known"] == 1]
    assert len(unknown) == 2 and len(known) == 1  # 알 수 없음 2줄이 구분되어 남는다
    for r in unknown:  # 0을 넣어 알려진 것처럼 보이게 하지 않는다
        assert r["input_tokens"] is None and r["output_tokens"] is None and r["cost_usd"] is None
    assert known[0]["cost_usd"] > 0

    spent = rig.observer.spend_usd_since(0)
    assert spent == known[0]["cost_usd"]  # 합계는 사용량 있는 1번만 합산된다
    assert rig.kernel._spent_today() == spent  # 한도 판정이 쓰는 값도 알려진 합계 그대로

    status_line = rig.sink.responses[-1].status  # CLI 답 끝 상태 줄
    assert NOTE in status_line
    for text in status_command_texts(rig, gw):  # /상태
        assert NOTE in text
    state = web_state(config, gw, rig)  # 웹 설정 패널
    assert state["uncounted_note"] == NOTE
    js = APP_JS.read_text(encoding="utf-8")
    assert re.search(r'row\("오늘 환산 비용".*s\.uncounted_note', js)  # 설정 패널의 사용량 줄 뒤에 붙인다


def test_c1_no_unknown_means_no_uncounted_text_anywhere(tmp_path):
    config = load_config()
    gw = Gateway(policy=config.approval_policy())
    rig = make_rig(tmp_path, [text_response("하나")], config=config, approver=gw, clock=FakeClock())
    rig.kernel.handle("하나")
    assert "미집계" not in rig.sink.responses[-1].status
    for text in status_command_texts(rig, gw):
        assert "미집계" not in text
    assert not web_state(config, gw, rig)["uncounted_note"]


def test_c1_daily_limit_still_uses_only_the_known_total(tmp_path):
    """하루 한도는 알려진 합계로만 판정한다. 알 수 없음은 추정해 채우지 않고 막지도 않는다."""
    config = load_config()
    one_call = call_cost_usd(100, 0, 10, config.price_table())  # text_response 기본 사용량 한 번의 환산 비용
    config.raw["budget"]["daily_usd"] = one_call * 1.5  # 알려진 호출 1번은 한도 아래, 2번이면 넘는다
    rig = make_rig(tmp_path, [no_usage("a"), no_usage("b"), no_usage("c"), text_response("d"),
                              text_response("e"), text_response("f")], config=config, clock=FakeClock())
    for text in ("a", "b", "c", "d"):
        rig.kernel.handle(text)
        assert rig.sink.responses[-1].outcome == "answer"
    rig.kernel.handle("e")  # 알려진 합계(1번)가 한도 아래라 진행한다
    assert rig.sink.responses[-1].outcome == "answer"
    rig.kernel.handle("f")  # 알려진 합계(2번)가 한도 이상이라 이전처럼 멈춘다
    assert "하루 상한에 닿음" in rig.sink.responses[-1].text and len(rig.model.requests) == 5
