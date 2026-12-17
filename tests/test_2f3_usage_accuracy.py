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
from ohbuba.errors import ModelError
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.web.run import run_web
from ohbuba.models.base import ModelResponse, Usage
from ohbuba.models.fake import text_response
from ohbuba.models.recovery import RATE, SERVER, ProviderError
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


# ------------------------------------------------------------------ C2 상태 열과 실패한 시도 기록
MARK_IN = "요청본문표식-" + "Kx7Qp2" * 3  # 사용자 요청 내용(장부에 들어가면 안 됨)
MARK_OUT = "응답본문표식-" + "Vb4Lm9" * 3  # 모델 응답 내용
MARK_ERR = "오류원문표식-" + "Jd3Rt8" * 3  # 공급자 오류 메시지 원문(비밀이 섞일 수 있음)

OLD_CALLS = """
CREATE TABLE runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, started_at REAL NOT NULL, ended_at REAL,
    status TEXT NOT NULL DEFAULT 'running');
CREATE TABLE calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES runs(id), session_id TEXT NOT NULL,
    conv_id TEXT NOT NULL, purpose TEXT NOT NULL, model TEXT NOT NULL, started_at REAL NOT NULL,
    latency_sec REAL NOT NULL, input_tokens INTEGER, output_tokens INTEGER, cached_tokens INTEGER,
    tool_calls INTEGER NOT NULL DEFAULT 0, slow INTEGER NOT NULL DEFAULT 0, cost_usd REAL, search_calls INTEGER);
"""


def make_old_ledger(path: Path, t: float) -> list[tuple]:
    """2F-3 이전 구조의 장부(usage_known·status 열 없음)를 만들고 넣은 줄을 돌려준다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(OLD_CALLS)
    con.execute("INSERT INTO runs (session_id, started_at) VALUES ('old', ?)", (t,))
    old = [
        (1, "old", "c0", "chat", "grok-4.7", t, 1.0, 1000, 50, 0, 0, 0, 0.002, None),
        (1, "old", "c0", "chat", "grok-4.7", t, 1.0, None, None, None, 0, 0, None, None),  # 예전 사용량 없음 줄
        (1, "old", "c0", "failed", "grok-4.7", t, 0.0, 300, 0, 0, 0, 0, 0.0006, None),
    ]
    con.executemany("INSERT INTO calls (run_id, session_id, conv_id, purpose, model, started_at, latency_sec,"
                    " input_tokens, output_tokens, cached_tokens, tool_calls, slow, cost_usd, search_calls)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", old)
    con.commit()
    con.close()
    return old


def rate_limited_then_ok(request):
    raise ProviderError(f"요청이 너무 많음(HTTP 429) {MARK_ERR}", MARK_ERR, "잠시 기다렸다가 다시 시도합니다.",
                        kind=RATE, status=429)


def run_429_then_success(tmp_path, clock):
    config = load_config()
    gw = Gateway(policy=config.approval_policy())
    rig = make_rig(tmp_path, [rate_limited_then_ok, text_response(MARK_OUT)], config=config, approver=gw,
                   clock=clock)
    rig.kernel.handle(f"알려 줘 {MARK_IN}")
    assert rig.sink.responses[-1].outcome == "answer" and MARK_OUT in rig.sink.responses[-1].text
    return config, gw, rig


def assert_failed_attempt_recorded(config, gw, rig, new_rows):
    failed, ok = new_rows
    assert failed["status"] == "rate_limit:429" and failed["attempt"] == 1  # 상태와 시도 번호
    assert failed["input_tokens"] is None and failed["cost_usd"] is None  # 비용을 알 수 없다(0을 넣지 않음)
    assert ok["status"] == "ok" and ok["usage_known"] == 1
    for row in rig.observer.rows("calls") + rig.observer.rows("events"):  # 요청·응답·오류 원문이 장부에 없다
        flat = " ".join(str(v) for v in row.values())
        assert MARK_IN not in flat and MARK_OUT not in flat and MARK_ERR not in flat

    status_line = rig.sink.responses[-1].status
    assert "실패한 시도" not in status_line and "미집계" not in status_line  # 상태 줄에는 없다, 미집계로 세지 않는다
    for text in status_command_texts(rig, gw):
        assert "실패한 시도 1회(오늘)" in text and "미집계" not in text  # /상태에만 보인다
    state = web_state(config, gw, rig)
    assert "실패한 시도" not in str(state) and not state["uncounted_note"]  # 설정 패널에는 없다


def test_c2_failed_attempt_leaves_one_row_without_content(tmp_path):
    config, gw, rig = run_429_then_success(tmp_path, FakeClock())
    rows = rig.observer.rows("calls")
    assert len(rows) == 2
    assert_failed_attempt_recorded(config, gw, rig, rows)


def test_c2_old_ledger_rows_stay_and_count_as_success(tmp_path, ohbuba_home):
    clock = FakeClock()
    old = make_old_ledger(ohbuba_home / "state.db", clock.time())
    config, gw, rig = run_429_then_success(tmp_path, clock)
    rows = rig.observer.rows("calls")
    assert len(rows) == 5
    for row, before in zip(rows[:3], old, strict=True):  # 이전 줄은 그대로이고 성공·알려짐으로 간주된다
        assert tuple(row[k] for k in ("run_id", "session_id", "conv_id", "purpose", "model", "started_at",
                                      "latency_sec", "input_tokens", "output_tokens", "cached_tokens",
                                      "tool_calls", "slow", "cost_usd", "search_calls")) == before
        assert row["status"] == "ok" and row["usage_known"] == 1
    assert_failed_attempt_recorded(config, gw, rig, rows[3:])


def test_c2_server_and_unclassified_failures_get_their_own_status(tmp_path):
    def server_error(request):
        raise ProviderError("모델 서버 오류(HTTP 503)", MARK_ERR, "잠시 뒤 다시 시도합니다.", kind=SERVER, status=503)

    def stream_failed(request):
        raise ModelError("모델 응답이 실패로 끝남", MARK_ERR, "사용자에게 알리세요.")

    rig = make_rig(tmp_path, [server_error, text_response("끝"), stream_failed], clock=FakeClock())
    before = rig.observer.spend_usd_since(0)
    rig.kernel.handle("하나")
    rig.kernel.handle("둘")
    assert rig.sink.responses[-1].outcome == "error"
    rows = rig.observer.rows("calls")
    assert [(r["purpose"], r["status"], r["attempt"]) for r in rows] == [
        ("failed", "server:503", 1), ("chat", "ok", None), ("failed_unbilled", "error", 1)]
    assert rows[0]["cost_usd"] > 0 and rig.observer.spend_usd_since(0) > before  # 서버 오류의 추정 비용은 기존대로 합산
    assert all(MARK_ERR not in " ".join(str(v) for v in r.values()) for r in rows)
