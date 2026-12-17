"""2F-5 화면 보강(지시서 Rev 2.22): 항목마다 시험(E8, E9, E7, E4, E5, E6, E3·E2(UI1), E1). 가짜 모델과 격리 환경만 쓴다."""

from __future__ import annotations

import http.client
import json

from fakes import FakeClock
from ohbuba.gateway.web import server as server_mod
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.gateway.web.server import COOKIE, WebServer


def web_req(port, method, path, *, cookie=None, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    sent = {"Host": f"127.0.0.1:{port}", **(headers or {})}
    if cookie is not None:
        sent["Cookie"] = f"{COOKIE}={cookie}"
    if method == "POST":
        sent["Origin"] = f"http://127.0.0.1:{port}"
        sent["Content-Type"] = "application/json"
    conn.request(method, path, body=None if body is None else json.dumps(body).encode(), headers=sent)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp, raw


def login(port):
    resp, _ = web_req(port, "GET", "/")
    return resp.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]


# ------------------------------------------------------------------ E8 차단 표 상한과 만료
def test_e8_blocked_table_stays_capped_expires_and_never_releases_a_blocked_address(monkeypatch):
    assert server_mod.BLOCK_AFTER == 5 and server_mod.BLOCK_SEC == 60  # 5회 실패, 60초는 그대로
    monkeypatch.setattr(server_mod, "MAX_BLOCKED", 5, raising=False)  # 상한이 작아도 같은 규칙이 지켜지는지 본다
    clock = FakeClock()
    server = WebServer(WebAdapter(), port=0, clock=clock)

    def block(address):
        for _ in range(server_mod.BLOCK_AFTER):
            server.count_bad_input(address)

    block("10.0.0.1")  # 먼저 막힌 주소(가장 오래된 차단 항목)
    assert server.blocked("10.0.0.1")
    for i in range(40):  # 서로 다른 주소로 상한을 크게 넘긴다
        block(f"10.1.{i // 200}.{i % 200}")
        assert len(server._blocked) <= server_mod.MAX_BLOCKED
    assert server.blocked("10.0.0.1")  # 상한 때문에 풀리지 않는다
    assert server.blocked("10.1.0.39")

    clock.advance(server_mod.BLOCK_SEC + 1)
    assert not server.blocked("10.0.0.1") and not server.blocked("10.1.0.39")  # 차단 시간이 지나면 풀린다
    server.count_bad_input("10.2.0.1")  # 아무 실패나 정리를 부른다
    assert server._blocked == {}  # 만료된 항목은 지워진다

    block("10.3.0.1")  # 상한 안에서는 지금처럼 그 주소만 막는다
    assert server.blocked("10.3.0.1") and not server.blocked("10.3.0.2")


# ------------------------------------------------------------------ E9 웹 중지 응답의 취소 개수
def _web_gateway():
    from ohbuba.gateway.cards import ApprovalPolicy
    from ohbuba.gateway.hub import Gateway
    from ohbuba.gateway.web.adapter import WEB_CAPABILITIES, WEB_SECURITY

    gw = Gateway(clock=FakeClock(), policy=ApprovalPolicy())
    adapter = WebAdapter()
    gw.connect("web", adapter, security=WEB_SECURITY, capabilities=WEB_CAPABILITIES, remote=False)
    return gw, adapter


def _user(text):
    from ohbuba.gateway.events import USER_MESSAGE, Event

    return Event(USER_MESSAGE, "s", "web", "u1", {"text": text})


def test_e9_stop_response_carries_the_cancelled_count_and_the_screen_line():
    from test_ui_rework import APP_JS

    gw, adapter = _web_gateway()
    server = WebServer(adapter, port=0, clock=FakeClock())
    server.start()
    try:
        cookie = login(server.port)
        assert gw.submit(_user("지금 작업")) == "run"
        assert gw.submit(_user("둘")) == "queued" and gw.submit(_user("셋")) == "queued"
        resp, raw = web_req(server.port, "POST", "/stop", cookie=cookie, body={})
        body = json.loads(raw)
        assert resp.status == 200 and body["result"] == "stopping"  # 중지 응답은 이전과 같다
        assert body["cancelled"] == 2 and body["notice"] == "대기 중이던 2개를 취소했습니다."
        assert gw.stop_requested is True and gw.queue.waiting() == 0  # 중지 동작도 이전과 같다
        body = json.loads(web_req(server.port, "POST", "/stop", cookie=cookie, body={})[1])
        assert body["cancelled"] == 0 and body["notice"] == ""  # 0이면 문구가 없다
    finally:
        server.stop()
    stop_js = APP_JS[APP_JS.index('$("btn-stop-now").onclick'):]
    stop_js = stop_js[:stop_js.index("\n")]
    assert "r.notice" in stop_js and "setProgress(r.notice)" in stop_js  # 화면은 서버가 준 문구를 그대로(0이면 빈 문자열) 보인다
