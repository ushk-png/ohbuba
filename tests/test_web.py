"""C2 웹 채팅 화면: 접속 보안, 이벤트, 승인 카드, 중지, 마크다운 안전."""

from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import time
from pathlib import Path

import pytest

from fakes import FakeClock
from ohbuba.attachments.store import Limits as store_limits
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.events import AGENT_RESPONSE, Event
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import SecurityDecl
from ohbuba.gateway.web.adapter import WEB_CAPABILITIES, WEB_SECURITY, WebAdapter
from ohbuba.gateway.web.markdown import to_html
from ohbuba.gateway.web.server import COOKIE, WebServer
from ohbuba.kernel.exit import Response
from ohbuba.safety.approval import Card, action_hash

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)


class Rig:
    def __init__(self, *, lan=False, clock=None, policy=None, remote=False):
        self.clock = clock or FakeClock()
        self.gw = Gateway(clock=self.clock, policy=policy or ApprovalPolicy())
        self.adapter = WebAdapter(self.gw.policy, state_fn=lambda: {"goal": "목표", "profile": "coder"})
        self.gw.connect("web", self.adapter, security=WEB_SECURITY, capabilities=WEB_CAPABILITIES)
        self.server = WebServer(self.adapter, host="127.0.0.1", port=0, lan=lan, clock=self.clock,
                                session_id=self.gw.session_id)
        if lan:
            self.server.host = "127.0.0.1"  # 시험은 loopback에 묶고, LAN 주소는 가짜로 둔다
            self.server.lan_ips = ["192.168.0.7"]
        self.server.start()
        self.gw.start()
        self.adapter.start(self.gw)
        self.cookie = None
        if remote:
            self.server._is_local = lambda: False  # 사용하지 않음(아래 patch에서 처리)

    @property
    def port(self):
        return self.server.port

    def req(self, method, path, body=None, *, host="default", origin="default", cookie="default", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = dict(headers or {})
        h["Host"] = f"127.0.0.1:{self.port}" if host == "default" else host
        if method == "POST":
            h["Origin"] = f"http://127.0.0.1:{self.port}" if origin == "default" else origin
            h["Content-Type"] = "application/json"
        if cookie == "default" and self.cookie:
            h["Cookie"] = f"{COOKIE}={self.cookie}"
        elif cookie not in ("default", None):
            h["Cookie"] = f"{COOKIE}={cookie}"
        data = None if body is None else json.dumps(body).encode()
        conn.request(method, path, body=data, headers=h)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp, raw

    def login(self):
        resp, _ = self.req("GET", f"/?token={self.server.token}")
        assert resp.status == 302
        cookie = resp.getheader("Set-Cookie")
        self.cookie = cookie.split(";")[0].split("=", 1)[1]
        return cookie

    def close(self):
        self.server.stop()


@pytest.fixture
def rig():
    r = Rig()
    yield r
    r.close()


@pytest.fixture
def authed(rig):
    rig.login()
    return rig


def card(risk="warning", args=None):
    args = args or {"command": "ls"}
    return Card(title="셸 실행", tool="shell_run", command_text="ls", impact="읽기", reversible="예",
                reasons=["이유"], action_hash=action_hash("shell_run", args), args=args, risk=risk)


# ------------------------------------------------------------------ 접속 보안
def test_request_without_cookie_is_refused_except_the_first_page_on_this_computer(rig):
    for path in ("/events", "/api/history", "/api/state", "/app.js"):
        resp, _ = rig.req("GET", path)
        assert resp.status == 401, path
    resp, _ = rig.req("POST", "/message", {"text": "x"})
    assert resp.status == 401


def test_this_computer_opens_without_a_token_and_gets_a_session_cookie(rig):
    """Rev 2.13: 이 컴퓨터(loopback)에서 화면 주소만 열면 쿠키를 받아 바로 쓴다. 쿠키 속성은 그대로다."""
    resp, _ = rig.req("GET", "/", cookie=None)
    assert resp.status == 302 and resp.getheader("Location") == "/"
    cookie = resp.getheader("Set-Cookie")
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    value = cookie.split(";")[0].split("=", 1)[1]
    resp, body = rig.req("GET", "/", cookie=value)
    assert resp.status == 200 and b"OhBuba" in body
    assert rig.req("GET", "/api/state", cookie=value)[0].status == 200
    assert rig.req("GET", "/", host="evil.example:80", cookie=None)[0].status == 403  # Host 검사는 그대로


def test_other_devices_still_need_the_token(rig, monkeypatch):
    from ohbuba.gateway.web import server as web_server

    monkeypatch.setattr(web_server, "is_loopback", lambda client: False)  # LAN 기기에서 온 요청인 것처럼
    resp, _ = rig.req("GET", "/", cookie=None)
    assert resp.status == 401 and resp.getheader("Set-Cookie") is None
    assert rig.req("GET", f"/?token={rig.server.token}", cookie=None)[0].status == 302


def test_wrong_token_is_refused_and_does_not_set_a_cookie(rig):
    resp, _ = rig.req("GET", "/?token=nope")
    assert resp.status == 403 and resp.getheader("Set-Cookie") is None


def test_token_becomes_a_httponly_samesite_strict_cookie_and_is_single_use(rig):
    cookie = rig.login()
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert rig.server.token not in cookie  # 토큰 자체가 쿠키가 되지 않는다
    resp, _ = rig.req("GET", "/api/state")
    assert resp.status == 200
    resp, _ = rig.req("GET", f"/?token={rig.server.token}", cookie=None)  # 같은 토큰을 다시 쓸 수 없다
    assert resp.status == 403
    assert len(rig.server.token) >= 43  # 256비트


def test_redirect_drops_the_token_from_the_address(rig):
    resp, _ = rig.req("GET", f"/?token={rig.server.token}")
    assert resp.getheader("Location") == "/"


def test_wrong_host_is_refused_even_with_valid_cookie(authed):
    for host in ("evil.example.com", f"evil.example.com:{authed.port}", "127.0.0.1", f"192.168.0.7:{authed.port}"):
        resp, _ = authed.req("GET", "/api/state", host=host)
        assert resp.status == 403, host
    resp, _ = authed.req("GET", f"/?token={authed.server.token}", host="evil.example.com")
    assert resp.status == 403  # 토큰 요청도 Host를 먼저 본다
    for ok in (f"localhost:{authed.port}", f"127.0.0.1:{authed.port}"):
        resp, _ = authed.req("GET", "/api/state", host=ok)
        assert resp.status == 200


def test_wrong_or_missing_origin_on_post_is_refused(authed):
    for origin in ("http://evil.example.com", f"http://127.0.0.1:{authed.port + 1}", "null", "https://127.0.0.1"):
        resp, _ = authed.req("POST", "/message", {"text": "hi"}, origin=origin)
        assert resp.status == 403, origin
    conn = http.client.HTTPConnection("127.0.0.1", authed.port, timeout=5)  # Origin 헤더 없음
    conn.request("POST", "/message", body=b'{"text":"hi"}', headers={
        "Host": f"127.0.0.1:{authed.port}", "Cookie": f"{COOKIE}={authed.cookie}", "Content-Type": "application/json"})
    assert conn.getresponse().status == 403
    resp, _ = authed.req("POST", "/message", {"text": "hi"}, cookie=None)
    assert resp.status == 401  # 쿠키 없음


def test_five_wrong_tokens_in_a_row_block_the_address_for_a_minute():
    clock = FakeClock()
    rig = Rig(clock=clock)
    try:
        for _ in range(5):
            resp, _ = rig.req("GET", "/?token=bad")
            assert resp.status == 403
        resp, _ = rig.req("GET", f"/?token={rig.server.token}")  # 맞는 토큰도 막힌 동안은 거부
        assert resp.status == 429
        clock.advance(61)
        resp, _ = rig.req("GET", f"/?token={rig.server.token}")
        assert resp.status == 302
    finally:
        rig.close()


def test_security_headers_csp_and_no_external_resources(authed):
    resp, body = authed.req("GET", "/")
    csp = resp.getheader("Content-Security-Policy")
    assert "default-src 'none'" in csp and "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert "http" not in csp.replace("'self'", "")  # 외부 출처 없음
    assert resp.getheader("X-Content-Type-Options") == "nosniff" and resp.getheader("Cache-Control") == "no-store"
    html = body.decode()
    assert "<script src=\"/app.js\">" in html and "cdn" not in html.lower()
    assert "onclick=" not in html and "style=" not in html  # 인라인 스크립트·스타일 없음
    js = authed.req("GET", "/app.js")[1].decode()
    assert "http://" not in js and "https://" not in js  # 외부 주소로 나가는 코드 없음


def test_unknown_path_and_oversize_or_bad_json_are_handled(authed):
    assert authed.req("GET", "/nope")[0].status == 404
    conn = http.client.HTTPConnection("127.0.0.1", authed.port, timeout=5)
    conn.request("POST", "/message", body=b"not json", headers={
        "Host": f"127.0.0.1:{authed.port}", "Origin": f"http://127.0.0.1:{authed.port}",
        "Cookie": f"{COOKIE}={authed.cookie}"})
    assert conn.getresponse().status == 400
    resp, _ = authed.req("POST", "/message", {"text": "   "})
    assert resp.status == 400


# ------------------------------------------------------------------ --lan
def test_lan_mode_keeps_token_and_host_checks_and_has_no_warning_card():
    rig = Rig(lan=True)
    try:
        resp, _ = rig.req("GET", "/api/state")
        assert resp.status == 401  # 토큰 검사 유지
        rig.login()
        assert rig.req("GET", "/api/state", host=f"192.168.0.7:{rig.port}")[0].status == 200  # LAN 주소 허용
        assert rig.req("GET", "/api/state", host=f"10.9.9.9:{rig.port}")[0].status == 403  # 모르는 주소는 거부
        assert rig.req("GET", "/api/state", host="evil.example.com")[0].status == 403
        _, raw = rig.req("GET", "/api/history")
        assert not [i for i in json.loads(raw)["items"] if i["type"] == "card"]  # 경고 카드를 만들지 않는다
        assert rig.server.lan_urls() == [f"http://192.168.0.7:{rig.port}/?token={rig.server.token}"]
    finally:
        rig.close()


def test_without_lan_a_lan_host_is_refused(authed):
    authed.server.lan_ips = ["192.168.0.7"]
    assert authed.req("GET", "/api/state", host=f"192.168.0.7:{authed.port}")[0].status == 403


# ------------------------------------------------------------------ 대화와 복원
def test_message_goes_to_the_gateway_and_reply_comes_back_as_an_item(authed):
    resp, raw = authed.req("POST", "/message", {"text": "안녕"})
    assert json.loads(raw)["result"] == "run"
    authed.gw.run_pending(lambda task: authed.gw.deliver(Response("answer", "**반갑습니다**", "── 호출 1회")))
    items = json.loads(authed.req("GET", "/api/history")[1])["items"]
    assert [i["type"] for i in items] == ["user", "assistant"]
    assert items[0]["text"] == "안녕" and "<strong>반갑습니다</strong>" in items[1]["html"]
    assert items[1]["status"] == "── 호출 1회"


def test_reload_restores_conversation_and_pending_card(authed):
    authed.req("POST", "/message", {"text": "작업"})
    authed.adapter.present_approval(_view(card()))
    hist = json.loads(authed.req("GET", "/api/history")[1])
    assert [i["type"] for i in hist["items"]] == ["user", "card"] and hist["items"][1]["state"] == "pending"
    assert hist["local"] is True and hist["last_seq"] >= 2


def test_sse_streams_new_events_and_resumes_after_last_id(authed):
    conn = http.client.HTTPConnection("127.0.0.1", authed.port, timeout=5)
    conn.request("GET", "/events?after=0", headers={"Host": f"127.0.0.1:{authed.port}",
                                                    "Cookie": f"{COOKIE}={authed.cookie}"})
    resp = conn.getresponse()
    assert resp.status == 200 and resp.getheader("Content-Type").startswith("text/event-stream")
    authed.adapter.send(Event(AGENT_RESPONSE, "s", "web", payload={"text": "첫째", "status": ""}))
    seen = _read_sse(resp, 1)
    assert seen[0][1] == "item" and seen[0][2]["text"] == "첫째"
    last = seen[0][0]
    conn.close()
    authed.adapter.send(Event(AGENT_RESPONSE, "s", "web", payload={"text": "둘째", "status": ""}))
    conn2 = http.client.HTTPConnection("127.0.0.1", authed.port, timeout=5)  # 끊겼다 이어짐: 마지막 순번 이후만
    conn2.request("GET", "/events", headers={"Host": f"127.0.0.1:{authed.port}", "Last-Event-ID": str(last),
                                             "Cookie": f"{COOKIE}={authed.cookie}"})
    seen2 = _read_sse(conn2.getresponse(), 1)
    assert seen2[0][2]["text"] == "둘째"
    conn2.close()


def _read_sse(resp, count):
    events, cur = [], {}
    while len(events) < count:
        line = resp.fp.readline().decode().rstrip("\n")
        if line.startswith("id: "):
            cur["id"] = int(line[4:])
        elif line.startswith("event: "):
            cur["event"] = line[7:]
        elif line.startswith("data: "):
            cur["data"] = json.loads(line[6:])
        elif line == "" and cur:
            if cur["event"] != "progress":  # "지금 시작됨" 같은 일시 표시는 건너뛴다
                events.append((cur["id"], cur["event"], cur["data"]))
            cur = {}
    return events


def _view(c):
    from ohbuba.gateway.base import ApprovalView
    return ApprovalView("cid123", c, c.risk, True, "", 0, c.action_hash[:8], time.time() + 600)


def test_busy_reply_and_errors_show_as_notices(authed):
    for i in range(5):
        authed.req("POST", "/message", {"text": f"m{i}"})
    items = json.loads(authed.req("GET", "/api/history")[1])["items"]
    assert any(i["type"] == "notice" and "작업 중" in i["text"] for i in items)
    assert sum(1 for i in items if i["type"] == "user") == 4  # 거절된 메시지는 말풍선으로 남기지 않는다


# ------------------------------------------------------------------ 승인 카드
def _ask_in_thread(rig, c):
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("ok", rig.gw.ask(c)))
    t.start()
    for _ in range(300):
        if rig.adapter.pending_cards():
            break
        time.sleep(0.01)
    return t, out


def test_approve_via_post_unblocks_the_kernel_and_marks_the_card(authed):
    t, out = _ask_in_thread(authed, card())
    cid = authed.adapter.pending_cards()[0]["card_id"]
    resp, raw = authed.req("POST", "/approve", {"card_id": cid, "approved": True})
    t.join(5)
    assert json.loads(raw)["result"] == "approved" and out["ok"] is True
    items = json.loads(authed.req("GET", "/api/history")[1])["items"]
    assert [i["state"] for i in items if i["type"] == "card"] == ["approved"]
    assert json.loads(authed.req("POST", "/approve", {"card_id": cid, "approved": True})[1])["result"] == "used"


def test_deny_via_post(authed):
    t, out = _ask_in_thread(authed, card())
    cid = authed.adapter.pending_cards()[0]["card_id"]
    assert json.loads(authed.req("POST", "/approve", {"card_id": cid, "approved": False})[1])["result"] == "denied"
    t.join(5)
    assert out["ok"] is False


def test_expired_card_is_marked_expired_and_late_approval_is_refused():
    clock = FakeClock()
    rig = Rig(clock=clock)
    try:
        rig.login()
        t, out = _ask_in_thread(rig, card())
        cid = rig.adapter.pending_cards()[0]["card_id"]
        clock.advance(901)  # 기본 만료 15분(2F-28)
        t.join(5)
        assert out["ok"] is False
        items = json.loads(rig.req("GET", "/api/history")[1])["items"]
        assert [i["state"] for i in items if i["type"] == "card"] == ["expired"]
        assert json.loads(rig.req("POST", "/approve", {"card_id": cid, "approved": True})[1])["result"] == "expired"
        assert any(i["type"] == "notice" and "다시 보내세요" in i["text"] for i in items)
    finally:
        rig.close()


def test_card_text_is_redacted_before_it_reaches_the_screen(authed):
    key = "xai-" + "Qw3Er4Ty" * 5
    c = card()
    c = Card(**{**c.__dict__, "command_text": f"curl -H 'x: {key}'", "reasons": [f"키 {key}"]})
    authed.adapter.present_approval(_view(c))
    raw = authed.req("GET", "/api/history")[1].decode()
    assert key not in raw and "Qw3Er4Ty" not in raw


def test_remote_client_sees_high_risk_card_disabled_and_cannot_approve(authed, monkeypatch):
    t, out = _ask_in_thread(authed, card(risk="high"))
    cid = authed.adapter.pending_cards()[0]["card_id"]
    items = json.loads(authed.req("GET", "/api/history")[1])["items"]
    assert items[-1]["can_approve"] is True  # 로컬(127.0.0.1)은 승인 가능
    remote = authed.adapter.view_item(authed.adapter._items[items[-1]["seq"]], False)
    assert remote["can_approve"] is False and "컴퓨터에서 확인해 주세요" in remote["blocked_reason"]
    out_remote = authed.adapter.respond(cid, True, "", local=False)  # 원격 승인은 서버가 거부
    assert out_remote["result"] == "high_risk_remote"
    authed.gw.request_stop()
    t.join(5)


def test_remote_external_card_requires_hash_confirmation_when_configured():
    rig = Rig(policy=ApprovalPolicy(confirm_hash_chars=4))
    try:
        rig.login()
        ext = card(risk="external")
        t, out = _ask_in_thread(rig, ext)
        cid = rig.adapter.pending_cards()[0]["card_id"]
        item = rig.adapter._items[rig.adapter.pending_cards()[0]["seq"]]
        assert rig.adapter.view_item(item, False)["confirm_chars"] == 4
        assert rig.adapter.view_item(item, True)["confirm_chars"] == 0
        assert rig.adapter.respond(cid, True, "", local=False)["result"] == "confirm_required"
        assert rig.adapter.respond(cid, True, ext.action_hash[:4], local=False)["result"] == "approved"
        t.join(5)
        assert out["ok"] is True
    finally:
        rig.close()


# ------------------------------------------------------------------ 중지·상태·설정
def test_stop_button_denies_pending_card_and_flags_the_kernel(authed):
    t, out = _ask_in_thread(authed, card())
    resp, raw = authed.req("POST", "/stop", {})
    t.join(5)
    assert json.loads(raw)["result"] == "stopping" and out["ok"] is False
    assert authed.gw.stop_requested is True
    authed.gw.begin_task()
    assert authed.gw.stop_requested is False


def test_kernel_stops_the_task_when_stop_is_requested(tmp_path):
    from fakes import make_rig
    from ohbuba.models.fake import text_response, tool_response

    gw = Gateway(clock=FakeClock())
    gw.request_stop()
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "x"})), text_response("끝")], approver=gw)
    rig.kernel.handle("무엇이든")
    reply = rig.sink.responses[0]
    assert reply.outcome == "error" and "사용자가 중지함" in reply.text


def test_state_panel_is_read_only_json_with_queue_and_cards(authed):
    authed.req("POST", "/message", {"text": "x"})
    state = json.loads(authed.req("GET", "/api/state")[1])
    assert state["goal"] == "목표" and state["queue"]["running"] is True and state["channels"]["web"] == "connected"
    assert state["stop_available"] is True and state["pending_cards"] == []
    assert authed.req("POST", "/api/state", {})[0].status in (404, 405, 501)  # 상태는 읽기 전용


def test_settings_post_routes_profile_and_new_conversation_as_commands(authed):
    authed.req("POST", "/settings", {"profile": "general"})
    authed.req("POST", "/settings", {"new": True})
    assert authed.gw.queue.running.text == "/프로필 general" and authed.gw.queue.waiting() == 1
    assert authed.req("POST", "/settings", {"profile": "evil"})[0].status == 400
    assert authed.req("POST", "/command", {"text": "그냥 글"})[0].status == 400


def test_connection_settings_open_only_from_loopback(authed, monkeypatch):
    resp, raw = authed.req("GET", "/api/connections")
    assert resp.status == 200 and "channels" in json.loads(raw)
    from ohbuba.gateway.web import server as srv
    monkeypatch.setattr(srv, "is_loopback", lambda addr: False)  # 원격에서 온 것처럼
    resp, raw = authed.req("GET", "/api/connections")
    assert resp.status == 403 and "이 컴퓨터에서 변경하세요" in json.loads(raw)["error"]
    hist = json.loads(authed.req("GET", "/api/history")[1])
    assert hist["local"] is False


def test_web_registers_with_declared_trust_and_capabilities():
    assert WEB_SECURITY.trust_for(False) == "high" and WEB_SECURITY.trust_for(True) == "medium"
    assert WEB_CAPABILITIES.has("approval_buttons") and WEB_CAPABILITIES.has("sse")
    gw = Gateway(clock=FakeClock())
    gw.connect("web", WebAdapter(), security=SecurityDecl("high", "medium", True, remote_trust="medium"))
    assert gw.trust_of("web") == "high" and gw.trust_of("web", claimed="medium") == "medium"


def test_port_in_use_falls_forward_to_the_next_free_port():
    a = Rig()
    try:
        b = WebServer(WebAdapter(), port=a.port)
        b.start()
        try:
            assert b.port != a.port and b.port > a.port
        finally:
            b.stop()
    finally:
        a.close()


# ------------------------------------------------------------------ 마크다운 안전
@pytest.mark.parametrize("attack", [
    "<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "<iframe src='//evil'></iframe>",
    "[클릭](javascript:alert(1))", "[클릭](data:text/html,<script>1</script>)", "**<b onmouseover=x>**",
    "`<script>`", "```\n<script>alert(1)</script>\n```", "# <script>x</script>", "> <svg onload=x>",
])
def test_markdown_never_emits_live_script_or_event_handlers(attack):
    out = to_html(attack)
    low = out.lower()
    assert "<script" not in low and "<iframe" not in low and "<svg" not in low and "<img" not in low
    assert " onerror" not in low.replace("&", "") or "&lt;" in low
    assert "javascript:" not in low.split("href=")[1:] if "href=" in low else True
    assert 'href="javascript' not in low and 'href="data' not in low


def test_markdown_images_are_not_loaded_only_shown_as_text():
    out = to_html("![로고](https://evil.example.com/x.png?d=SECRET)")
    assert "<img" not in out and "src=" not in out and "이미지" in out and 'href="https://evil' not in out


def test_markdown_links_open_safely_and_formats_work():
    out = to_html("읽기 [문서](https://example.com/a?b=1&c=2) **굵게** *기울임* `코드`\n- 하나\n- 둘\n\n```py\nx = 1\n```")
    assert 'rel="noopener noreferrer"' in out and 'target="_blank"' in out and "&amp;c=2" in out
    assert "<strong>굵게</strong>" in out and "<em>기울임</em>" in out and "<code>코드</code>" in out
    assert "<ul>" in out and out.count("<li>") == 2 and 'class="copy"' in out and "x = 1" in re.sub(r"<[^>]+>", "", out)  # 색칠 표시를 빼면 코드 글자가 그대로


def test_markdown_quote_in_link_label_cannot_break_out_of_attribute():
    out = to_html('[a](https://x.com/" onmouseover="alert(1))')
    assert 'onmouseover="' not in out


# ------------------------------------------------------------------ C5: 웹 올리기


def upload(rig, name, data, *, cookie="default", origin="default", length=None):
    conn = http.client.HTTPConnection("127.0.0.1", rig.port, timeout=5)
    h = {"Host": f"127.0.0.1:{rig.port}", "X-File-Name": name,
         "Origin": f"http://127.0.0.1:{rig.port}" if origin == "default" else origin,
         "Content-Length": str(len(data) if length is None else length)}
    if cookie == "default" and rig.cookie:
        h["Cookie"] = f"{COOKIE}={rig.cookie}"
    conn.putrequest("POST", "/upload", skip_host=True, skip_accept_encoding=True)
    for k, v in h.items():
        conn.putheader(k, v)
    conn.endheaders()
    conn.send(data if length is None else data[:length])
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, json.loads(raw or b"{}")


def test_upload_requires_login_and_same_origin(rig):
    assert upload(rig, "a.txt", b"hi")[0] == 401
    rig.login()
    assert upload(rig, "a.txt", b"hi", origin="http://evil.example")[0] == 403
    assert upload(rig, "a.txt", b"hi")[0] == 200


def test_upload_refuses_bad_type_and_oversize_without_reading(rig):
    rig.login()
    for name in ("run.exe", "RUN.DMG", "a.exe."):
        status, body = upload(rig, name, b"data")
        assert status == 400 and body["error"] == "실행 파일은 받지 않습니다", name
    status, body = upload(rig, "a.py", b"print(1)")
    assert status == 200
    rig.adapter.attach_limits = store_limits(max_file_bytes=100)
    status, body = upload(rig, "big.txt", b"a" * 50, length=50)
    assert status == 200
    conn = http.client.HTTPConnection("127.0.0.1", rig.port, timeout=5)
    conn.putrequest("POST", "/upload", skip_host=True, skip_accept_encoding=True)
    for k, v in {"Host": f"127.0.0.1:{rig.port}", "X-File-Name": "big.txt", "Content-Length": "5000000000",
                 "Origin": f"http://127.0.0.1:{rig.port}", "Cookie": f"{COOKIE}={rig.cookie}"}.items():
        conn.putheader(k, v)
    conn.endheaders()  # 본문을 보내지 않아도 크기만 보고 바로 거절한다
    resp = conn.getresponse()
    assert resp.status == 413
    conn.close()


@pytest.mark.parametrize(("extra", "status"), [(0, 400), (1, 413)])
def test_upload_100mb_boundary_with_a_faked_stream(rig, extra, status):
    """크기 머리글만 100MB로 알리고 몇 바이트만 보낸다. 한도 안이면 받기 시작하고(덜 올라옴), 넘으면 읽지 않고 거절한다."""
    rig.login()
    conn = http.client.HTTPConnection("127.0.0.1", rig.port, timeout=5)
    conn.putrequest("POST", "/upload", skip_host=True, skip_accept_encoding=True)
    for k, v in {"Host": f"127.0.0.1:{rig.port}", "X-File-Name": "big.txt", "Content-Length": str(100 * 1024 * 1024 + extra),
                 "Origin": f"http://127.0.0.1:{rig.port}", "Cookie": f"{COOKIE}={rig.cookie}"}.items():
        conn.putheader(k, v)
    conn.endheaders()
    if not extra:
        conn.send(b"abc")
        conn.sock.shutdown(socket.SHUT_WR)
    resp = conn.getresponse()
    assert resp.status == status
    conn.close()


def test_uploaded_file_travels_with_the_message_and_temp_is_removed_on_unstage(rig):
    rig.login()
    status, item = upload(rig, "../../note.txt", "안녕".encode())
    assert status == 200 and item["name"] == "note.txt"  # 경로 부분은 서버가 뺀다
    staged_path = rig.adapter._staged[item["id"]].path
    assert Path(staged_path).read_bytes() == "안녕".encode()
    resp, raw = rig.req("POST", "/unstage", {"id": item["id"]})
    assert resp.status == 200 and not Path(staged_path).exists()

    _, item2 = upload(rig, "memo.md", b"# hi")
    resp, raw = rig.req("POST", "/message", {"text": "읽어줘", "attachments": [item2["id"]]})
    assert json.loads(raw)["result"] == "run"
    task = rig.gw.queue.running
    assert [a.name for a in task.attachments] == ["memo.md"] and Path(task.attachments[0].path).exists()
    history = json.loads(rig.req("GET", "/api/history")[1])
    assert any("📎 memo.md" in i.get("text", "") for i in history["items"])


def test_message_may_be_attachments_only_but_not_empty(rig):
    rig.login()
    assert rig.req("POST", "/message", {"text": "", "attachments": []})[0].status == 400
    _, item = upload(rig, "a.txt", b"x")
    assert json.loads(rig.req("POST", "/message", {"text": "", "attachments": [item["id"]]})[1])["result"] == "run"


def test_unknown_attachment_ids_are_ignored(rig):
    rig.login()
    resp, raw = rig.req("POST", "/message", {"text": "hi", "attachments": ["nope"]})
    assert json.loads(raw)["result"] == "run" and rig.gw.queue.running.attachments == ()


def test_state_reports_attachment_limits_and_stage_is_cleaned_on_stop(rig):
    rig.login()
    state = json.loads(rig.req("GET", "/api/state")[1])
    assert state["attachments"]["max_files"] == 5 and state["attachments"]["max_file_mb"] == 100
    _, item = upload(rig, "a.txt", b"x")
    staged = Path(rig.adapter._staged[item["id"]].path)
    rig.server.stop()
    assert not staged.exists()
    rig.server._httpd = None  # fixture의 close()가 다시 멈추려 하지 않게
