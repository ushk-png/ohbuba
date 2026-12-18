"""점검 A 사용 편의성 '높음' 다섯 가지(폰 접속, 연결 끊김, LAN 켠 뒤 재시작·토큰, /설정 승인수준, 폰 서랍).

가짜 서버·임시 HOME만 쓴다. 브라우저가 없어 화면 스크립트는 원문을 읽어 확인하고, `node --check`는 따로 돌린다.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from ohbuba.gateway.web import server as web_server
from test_web import Rig

STATIC = Path(web_server.__file__).parent / "static"


def _js(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def _csrf(rig: Rig) -> str:
    resp, raw = rig.req("GET", "/api/connections")
    assert resp.status == 200
    return json.loads(raw)["csrf"]


@pytest.fixture
def lan_rig():
    r = Rig(lan=True)
    r.login()
    yield r
    r.close()


# ---------------------------------------------------------------- 1. 폰(같은 와이파이)에서 여는 길
def _phone(rig: Rig) -> tuple[int, dict]:
    resp, raw = rig.req("POST", "/api/connect/phone", {"csrf": _csrf(rig)})
    return resp.status, json.loads(raw)


def _lan_get(rig: Rig, path: str):
    return rig.req("GET", path, host=f"192.168.0.7:{rig.port}", cookie=None)


def test_this_computer_gets_a_fresh_one_time_phone_address(lan_rig, monkeypatch):
    monkeypatch.setitem(sys.modules, "qrcode", None)  # 선택 꾸러미가 없으면 주소만 준다
    terminal_token = lan_rig.server.token
    status, body = _phone(lan_rig)
    assert status == 200 and body["ok"] is True
    [url] = body["phone_urls"]
    assert url.startswith(f"http://192.168.0.7:{lan_rig.port}/?token=") and "qr_svg" not in body
    token = url.split("token=", 1)[1]
    assert token != terminal_token
    monkeypatch.setattr(web_server, "is_loopback", lambda addr: False)  # 폰(같은 와이파이)에서 연다
    resp, _ = _lan_get(lan_rig, f"/?token={token}")
    assert resp.status == 302 and resp.getheader("Set-Cookie")
    resp, page = _lan_get(lan_rig, f"/?token={token}")  # 같은 주소를 다시 쓸 수는 없다(한 번만)
    assert resp.status == 403 and resp.getheader("Set-Cookie") is None
    assert resp.getheader("Content-Type").startswith("text/html")
    assert "이미 쓴 주소" in page.decode() and "폰에서 열기" in page.decode()
    monkeypatch.setattr(web_server, "is_loopback", lambda addr: True)
    unused = _phone(lan_rig)[1]["phone_urls"][0].split("token=", 1)[1]
    _phone(lan_rig)  # 새 주소를 만들면 쓰지 않은 이전 주소도 더 쓸 수 없다
    monkeypatch.setattr(web_server, "is_loopback", lambda addr: False)
    resp, page = _lan_get(lan_rig, f"/?token={unused}")
    assert resp.status == 403 and "더 쓸 수 없는 주소" in page.decode()


def test_phone_address_comes_with_a_qr_svg_only_when_the_optional_package_is_installed(lan_rig):
    try:
        import qrcode  # noqa: F401
    except ImportError:
        assert "qr_svg" not in _phone(lan_rig)[1]
        return
    body = _phone(lan_rig)[1]
    assert body["qr_svg"].lstrip().startswith("<svg") and "<script" not in body["qr_svg"]


def test_other_devices_cannot_make_a_phone_address(lan_rig, monkeypatch):
    csrf = _csrf(lan_rig)
    before = lan_rig.server.token
    monkeypatch.setattr(web_server, "is_loopback", lambda addr: False)
    resp, raw = lan_rig.req("POST", "/api/connect/phone", {"csrf": csrf})
    assert resp.status == 403 and "이 컴퓨터에서" in json.loads(raw)["error"]
    assert lan_rig.server.token == before and "token=" not in raw.decode()


def test_phone_address_explains_what_to_do_when_wifi_access_is_off(tmp_path):
    rig = Rig()
    try:
        rig.login()
        rig.server.connect_flow.ctx.config_path = tmp_path / "config.yaml"
        before = rig.server.token
        status, body = _phone(rig)
        assert status == 400 and body["ok"] is False and "같은 와이파이에서 접속" in body["message"]
        assert "phone_urls" not in body and rig.server.token == before
        from ohbuba import config_store
        config_store.update({"channels.web.lan": True}, path=tmp_path / "config.yaml")  # 켰지만 아직 다시 켜지 않음
        status, body = _phone(rig)
        assert body["ok"] is False and body["restart"] is True and "재시작" in body["message"]
    finally:
        rig.close()


def test_browser_without_a_token_gets_a_korean_page_but_api_stays_json(lan_rig, monkeypatch):
    monkeypatch.setattr(web_server, "is_loopback", lambda addr: False)
    resp, page = _lan_get(lan_rig, "/")
    assert resp.status == 401 and resp.getheader("Content-Type").startswith("text/html")
    text = page.decode()
    assert "<html" in text and 'lang="ko"' in text and "폰에서 열기" in text and "{" not in text
    resp, page = _lan_get(lan_rig, "/?token=wrong-value")
    assert resp.status == 403 and resp.getheader("Content-Type").startswith("text/html")
    assert "주소가 맞지 않습니다" in page.decode()
    resp, raw = _lan_get(lan_rig, "/api/state")
    assert resp.status == 401 and resp.getheader("Content-Type").startswith("application/json")
    assert "error" in json.loads(raw)


def test_settings_offer_open_on_phone_and_show_the_address():
    page = _js("index.html")
    app = _js("app.js")
    assert 'id="web-phone"' in page and "폰에서 열기" in page and 'id="phone-box"' in page
    assert '"/api/connect/phone"' in app and "phone_urls" in app and "qr_svg" in app


# ---------------------------------------------------------------- 2. 서버가 꺼지거나 네트워크가 끊겼을 때
def _fn(source: str, name: str) -> str:
    start = source.index(f"  function {name}(")
    return source[start:source.index("\n  }\n", start)]


def test_failed_request_or_stream_shows_disconnected_instead_of_ready():
    app = _js("app.js")
    api = _fn(app, "api")
    assert "setOffline(true)" in api and "setOffline(false)" in api  # 응답이 오면 연결됨, fetch가 실패하면 끊김
    assert "throw" in api  # 부르는 쪽의 동작은 그대로(실패는 그대로 실패)
    offline = _fn(app, "setOffline")
    assert "연결 끊김" in offline and "drawAgent" in offline
    agent = _fn(app, "setAgent")
    assert "if (offline) return" in agent  # 끊긴 동안 마지막 "Ready"로 덮지 않는다
    css = _js("app.css")
    assert ".s-offline .dot" in css


def test_event_stream_retries_with_backoff():
    connect = _fn(_js("app.js"), "connect")
    assert "es.onerror" in connect and "es.close()" in connect and "setOffline(true)" in connect
    assert "Math.min(" in connect and "esRetry" in connect and "setTimeout(connect" in connect
    assert "es.onopen" in connect and "esRetry = 0" in connect


def test_send_clears_the_input_only_after_the_server_accepts():
    send = _fn(_js("app.js"), "send")
    accepted = send.index('r.result === "run" || r.result === "queued"')
    assert send.index('input.value = ""') > accepted  # 받기 전에는 비우지 않는다
    assert "staged = " in send[accepted:] and "renderChips()" in send[accepted:]
    assert "sending" in send  # 응답을 기다리는 동안 두 번 보내지 않는다
    assert "글은 입력창에 남겨 두었습니다" in send  # 연결이 끊겨 보내지 못하면 글이 그대로 남는다고 알린다


# ---------------------------------------------------------------- 3. 같은 와이파이를 켠 뒤 [지금 재시작]과 Telegram 토큰 저장
@pytest.fixture
def connect_rig(tmp_path, monkeypatch):
    from ohbuba import restart
    from test_web_connect import ConnectRig

    monkeypatch.delenv(restart.ENV_DEV, raising=False)  # 시험에서는 실제로 다시 켜지 않는다
    monkeypatch.delenv(restart.ENV_SERVICE, raising=False)
    r = ConnectRig(tmp_path)
    r.login()
    yield r
    r.close()


def test_this_computer_can_restart_and_save_the_telegram_token_with_wifi_access_on(connect_rig):
    from fake_telegram import FAKE_TOKEN
    from ohbuba.connect_flow import LAN_DENIED
    from ohbuba.secret_store import TELEGRAM_TOKEN

    resp, raw = connect_rig.post("/api/connect/web/lan", {"lan": True})
    assert resp.status == 200 and connect_rig.server.lan_locked()
    resp, raw = connect_rig.post("/api/connect/restart", {})
    assert resp.status != 403 and LAN_DENIED not in raw.decode() and "error" not in json.loads(raw)
    resp, raw = connect_rig.post("/api/connect/telegram/token", {"token": FAKE_TOKEN})
    assert resp.status == 200 and json.loads(raw)["ok"] is True and FAKE_TOKEN not in raw.decode()
    assert connect_rig.server.connect_flow.ctx.secret_store().load(TELEGRAM_TOKEN)[0] == FAKE_TOKEN
    resp, raw = connect_rig.post("/api/connect/disconnect", {"channel": "telegram", "confirm": True})
    assert resp.status == 403 and json.loads(raw)["error"] == LAN_DENIED  # 나머지 잠금은 그대로
    assert "이 컴퓨터에서만" not in LAN_DENIED  # 이 컴퓨터에서 눌러도 거부되는 일에 모순된 이유를 달지 않는다


def test_other_devices_still_cannot_restart_or_save_the_token_with_wifi_access_on(connect_rig, monkeypatch):
    from fake_telegram import FAKE_TOKEN
    from ohbuba.secret_store import TELEGRAM_TOKEN

    connect_rig.post("/api/connect/web/lan", {"lan": True})
    csrf = connect_rig.csrf()
    monkeypatch.setattr(web_server, "is_loopback", lambda addr: False)  # 같은 와이파이의 폰에서 온 요청
    for path, body in (("/api/connect/restart", {}), ("/api/connect/telegram/token", {"token": FAKE_TOKEN})):
        resp, raw = connect_rig.post(path, {**body, "csrf": csrf})
        assert resp.status == 403 and "이 컴퓨터에서" in json.loads(raw)["error"], path
    assert connect_rig.server.connect_flow.ctx.secret_store().load(TELEGRAM_TOKEN)[0] is None


def test_locked_buttons_say_why_and_token_and_restart_are_not_locked():
    app = _js("app.js")
    page = _js("index.html")
    load = _fn(app, "loadConnections")
    assert '"tg-save"' not in load and '"btn-restart"' not in load  # 이 컴퓨터에서는 잠그지 않는다
    assert '"tg-disconnect", "web-port-save", "web-disconnect"' in load
    assert "lock-note" in load and ".title" in load  # 꺼진 단추 옆과 단추 자체에 이유를 보인다
    assert 'id="tg-lock-note"' in page and 'id="web-lock-note"' in page


# ---------------------------------------------------------------- 4. /설정 승인수준이 실제 모드를 바꾼다
@pytest.fixture
def cmd_rig(tmp_path):
    from fakes import FakeClock, make_rig
    from ohbuba.gateway.cards import ApprovalPolicy
    from ohbuba.gateway.hub import Gateway
    from ohbuba.models.fake import text_response

    rig = make_rig(tmp_path, [text_response("답")])
    gw = Gateway(clock=FakeClock(), policy=ApprovalPolicy())
    rig.kernel._approver = gw  # 실행 중인 세션처럼 게이트웨이가 승인을 맡는다(웹·CLI와 같다)
    rig.gw = gw
    return rig


def _settings(rig, line: str, channel: str = "web", user: str = "web-local") -> str:
    from ohbuba.commands import handle_command

    return handle_command(line, rig.kernel, rig.observer, channel, user)


def _saved(rig) -> dict:
    from ohbuba.config import load_config

    return load_config(getattr(rig.kernel, "config_path", None)).raw["approvals"]


def test_approval_level_command_saves_the_mode_and_applies_it_to_this_session(cmd_rig):
    from ohbuba import config_store

    config_store.update({"approvals.mode": "high_only", "approvals.default_level": "few"})  # 첫 실행 안내로 저장된 모드가 있다
    out = _settings(cmd_rig, "/설정 승인수준 always")
    saved = _saved(cmd_rig)
    assert saved["mode"] == "medium_up" and saved["default_level"] == "few"  # 새 키를 저장하고 옛 키는 지우지 않는다
    assert cmd_rig.gw.approval_mode == "medium_up" and cmd_rig.gw.approval_default == "medium_up"
    assert "중위험까지 확인" in out and "지금 적용 중" in out
    out = _settings(cmd_rig, "/설정 승인수준 few")
    assert _saved(cmd_rig)["mode"] == "high_only" and cmd_rig.gw.approval_mode == "high_only" and "고위험만 확인" in out


def test_all_maps_to_high_only_and_never_saves_auto(cmd_rig):
    assert cmd_rig.gw.enable_auto_mode(local=True, confirmed=True) is None
    out = _settings(cmd_rig, "/설정 승인수준 all")
    assert _saved(cmd_rig)["mode"] == "high_only" and cmd_rig.gw.approval_mode == "high_only"
    assert "지금 적용 중: 고위험만 확인" in out and "자동" in out  # 자동 모드는 이 명령으로 켜지지 않는다고 알린다


def test_other_devices_cannot_change_the_approval_mode_by_command(cmd_rig):
    before = _saved(cmd_rig).get("mode", "")
    for channel, user in (("telegram", "42"), ("web", "web-remote")):
        out = _settings(cmd_rig, "/설정 승인수준 all", channel, user)
        assert "이 컴퓨터에서" in out and "바꿨습니다" not in out
    assert _saved(cmd_rig).get("mode", "") == before and cmd_rig.gw.approval_mode == "high_only"


# ---------------------------------------------------------------- 5. 폰에서 지난 대화를 누르면 서랍이 닫힌다
def test_opening_a_past_conversation_closes_the_drawer():
    open_view = _fn(_js("history.js"), "openView")
    shown = open_view.index('$("conv-view").hidden = false')
    assert "closeDrawer()" in open_view and open_view.index("closeDrawer()") < shown + 200  # 읽기 보기를 열 때 함께 닫는다
    assert open_view.index("closeDrawer()") > open_view.index("if (r.error)")  # 열지 못했으면 서랍은 그대로


def test_narrow_screens_get_a_tap_outside_backdrop_that_closes_the_drawer():
    page = _js("index.html")
    aside_end = page.index("</aside>", page.index('<aside id="sidebar"'))
    assert page[aside_end + len("</aside>"):].lstrip().startswith('<div id="sb-backdrop"')  # 서랍 바로 뒤의 형제
    assert '$("sb-backdrop").onclick = function () { setOpen(false); }' in _js("history.js")
    css = _js("app.css")
    narrow = css[css.index("@media (max-width:700px){"):]
    assert "#sidebar:not([hidden]) ~ .sb-backdrop" in narrow and ".sb-backdrop{display:none}" in css  # 넓은 화면에서는 없다
