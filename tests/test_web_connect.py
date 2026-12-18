"""M2 웹 [연결] 탭: loopback, CSRF, 토큰, 페어링, LAN, 비밀 미노출.

가짜 Bot API만 쓰고 실제 Telegram과 실제 홈 디렉터리는 쓰지 않는다.
토큰 원문은 테스트 이름과 단언 메시지에 남기지 않는다.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fake_telegram import FAKE_TOKEN, FakeBotApi
from fakes import FakeClock
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.telegram import BotApi
from ohbuba.gateway.web.adapter import WEB_CAPABILITIES, WEB_SECURITY, WebAdapter
from ohbuba.gateway.web.server import WebServer
from ohbuba.secret_store import TELEGRAM_TOKEN, SecretStore
from test_web import Rig

GOOD = FAKE_TOKEN
BAD = "9999:bad-token-value"


def _body(raw: bytes) -> dict:
    return json.loads(raw.decode() or "{}")


def _no_secret(payload: str, secret: str) -> None:
    assert secret not in payload


class ConnectRig(Rig):
    def __init__(self, tmp_path: Path, *, lan: bool = False):
        self.clock = FakeClock()
        self.gw = Gateway(clock=self.clock, policy=ApprovalPolicy())
        self.adapter = WebAdapter(self.gw.policy, state_fn=lambda: {"goal": "목표", "profile": "coder"})
        self.gw.connect("web", self.adapter, security=WEB_SECURITY, capabilities=WEB_CAPABILITIES)
        self.server = WebServer(self.adapter, host="127.0.0.1", port=0, lan=lan, clock=self.clock,
                                session_id=self.gw.session_id)
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.config_path = self.home / "config.yaml"
        self.bot = FakeBotApi(GOOD)
        flow = self.server.connect_flow
        flow.ctx.config_path = self.config_path
        flow.ctx.store = SecretStore(self.home)

        def api_for(token: str) -> BotApi:
            return BotApi(token, base_url=self.bot.base_url, timeout=5, clock=self.clock, sleep=lambda _s: None)

        flow.ctx.api_factory = api_for
        flow.clock = self.clock
        self.server.start()
        self.gw.start()
        self.adapter.start(self.gw)
        self.cookie = None

    def close(self):
        self.server.stop()
        self.bot.close()

    def csrf(self) -> str:
        resp, raw = self.req("GET", "/api/connections")
        assert resp.status == 200
        return _body(raw)["csrf"]

    def post(self, path: str, body: dict | None = None, **kw):
        data = dict(body or {})
        if "csrf" not in data and kw.get("with_csrf", True):
            data["csrf"] = self.csrf()
        kw.pop("with_csrf", None)
        return self.req("POST", path, data, **kw)


@pytest.fixture
def rig(tmp_path):
    r = ConnectRig(tmp_path)
    r.login()
    yield r
    r.close()


def test_non_loopback_refuses_save_delete_and_restart(rig, monkeypatch):
    import ohbuba.gateway.web.server as srv
    token = rig.csrf()  # CSRF는 loopback 조회에서만 받는다
    monkeypatch.setattr(srv, "is_loopback", lambda addr: False)
    for path, body in (
        ("/api/connect/telegram/token", {"token": GOOD}),
        ("/api/connect/telegram/users/remove", {"user_id": "1"}),
        ("/api/connect/disconnect", {"channel": "telegram", "confirm": True}),
        ("/api/connect/restart", {}),
    ):
        resp, raw = rig.post(path, {**body, "csrf": token})
        assert resp.status == 403, path
        assert "이 컴퓨터에서" in _body(raw)["error"]
        _no_secret(raw.decode(), GOOD)


def test_missing_or_mismatched_csrf_and_host_origin_are_refused(rig):
    resp, raw = rig.req("POST", "/api/connect/telegram/token", {"token": GOOD})
    assert resp.status == 403
    resp, raw = rig.post("/api/connect/telegram/token", {"token": GOOD, "csrf": "not-the-value"})
    assert resp.status == 403
    token = rig.csrf()
    resp, raw = rig.req("POST", "/api/connect/telegram/token", {"token": GOOD, "csrf": token},
                        host="evil.example")
    assert resp.status == 403
    resp, raw = rig.req("POST", "/api/connect/telegram/token", {"token": GOOD, "csrf": token},
                        origin="http://evil.example")
    assert resp.status == 403
    _no_secret(raw.decode(), GOOD)
    assert rig.server.connect_flow.ctx.secret_store().load(TELEGRAM_TOKEN)[0] is None


def test_bad_token_is_refused_in_plain_language_and_good_token_returns_bot_name_only(rig):
    resp, raw = rig.post("/api/connect/telegram/token", {"token": BAD})
    body = _body(raw)
    assert resp.status == 400 and body["ok"] is False
    assert "토큰" in body["message"]
    assert BAD not in raw.decode()
    resp, raw = rig.post("/api/connect/telegram/token", {"token": GOOD})
    body = _body(raw)
    assert resp.status == 200 and body["ok"] is True
    assert body["bot_name"] == "ohbuba_fake_bot"
    assert "token" not in body
    assert GOOD not in raw.decode()
    assert body["token_hint"].startswith(GOOD[:4])
    assert GOOD not in body["token_hint"]
    stored, _where = rig.server.connect_flow.ctx.secret_store().load(TELEGRAM_TOKEN)
    assert stored == GOOD


def test_pairing_code_dies_after_expiry_or_three_failures(rig):
    rig.post("/api/connect/telegram/token", {"token": GOOD})
    resp, raw = rig.post("/api/connect/telegram/pairing", {})
    body = _body(raw)
    assert body["ok"] is True and body["code"] and body["link"]
    code = body["code"]
    wrong = "000000"
    rig.bot.push_message(42, "/start " + wrong, date=rig.clock.time())
    rig.bot.push_message(42, "/start " + wrong, date=rig.clock.time())
    rig.bot.push_message(42, "/start " + wrong, date=rig.clock.time())
    resp, raw = rig.req("GET", "/api/connect/pairing")
    body = _body(raw)
    assert body["paired"] is False and body["discarded"] is True
    assert code not in (body.get("code") or "")
    rig.post("/api/connect/telegram/pairing", {})
    started = _body(rig.req("GET", "/api/connect/pairing")[1])
    assert started["active"] is True
    rig.clock.advance(5 * 60 + 1)
    resp, raw = rig.req("GET", "/api/connect/pairing")
    body = _body(raw)
    assert body["paired"] is False and body.get("active") is False


def test_disconnect_removes_token_from_secret_store(rig):
    rig.post("/api/connect/telegram/token", {"token": GOOD})
    assert rig.server.connect_flow.ctx.secret_store().load(TELEGRAM_TOKEN)[0] == GOOD
    resp, raw = rig.post("/api/connect/disconnect", {"channel": "telegram"})
    assert resp.status == 400  # 확인 플래그 없으면 지우지 않는다
    assert rig.server.connect_flow.ctx.secret_store().load(TELEGRAM_TOKEN)[0] == GOOD
    resp, raw = rig.post("/api/connect/disconnect", {"channel": "telegram", "confirm": True})
    body = _body(raw)
    assert resp.status == 200 and body["ok"] is True and body["restart"] is False
    assert rig.server.connect_flow.ctx.secret_store().load(TELEGRAM_TOKEN)[0] is None
    assert GOOD not in raw.decode()


def test_saved_token_is_absent_from_config_doctor_and_api(rig):
    rig.post("/api/connect/telegram/token", {"token": GOOD})
    rig.post("/api/connect/web/port", {"port": 8766})  # 설정을 실제로 쓰게 한다
    config_text = rig.config_path.read_text(encoding="utf-8")
    assert GOOD not in config_text
    assert "telegram_bot_token" not in config_text
    resp, raw = rig.req("GET", "/api/connections")
    assert GOOD not in raw.decode()
    resp, raw = rig.req("GET", "/api/connect/doctor")
    text = raw.decode()
    assert GOOD not in text
    assert "token_hint" not in text or GOOD not in text
    doctor = _body(raw)
    blob = json.dumps(doctor, ensure_ascii=False)
    assert GOOD not in blob


def test_enabling_lan_returns_address_then_disconnect_is_refused_but_this_computer_saves_the_token(rig):
    """점검 A(높음 3, 사용자 결정): 이 컴퓨터(loopback 소켓)에서는 LAN을 켠 뒤에도 토큰 저장이 된다. 원격 거부는
    test_non_loopback_refuses_save_delete_and_restart와 tests/test_review_a_high.py가 본다."""
    resp, raw = rig.post("/api/connect/web/lan", {"lan": True})
    body = _body(raw)
    assert resp.status == 200 and body["ok"] is True
    assert body["addresses"] and body["qr_text"]
    assert body["restart"] is True
    resp, raw = rig.post("/api/connect/disconnect", {"channel": "telegram", "confirm": True})
    assert resp.status == 403
    resp, raw = rig.post("/api/connect/telegram/token", {"token": GOOD})
    assert resp.status == 200
    assert GOOD not in raw.decode()
    assert rig.server.connect_flow.ctx.secret_store().load(TELEGRAM_TOKEN)[0] == GOOD


def test_restart_without_m1_explains_it_cannot_restart_itself(rig):
    resp, raw = rig.post("/api/connect/restart", {})
    body = _body(raw)
    assert body["ok"] is False
    assert "스스로 다시 켤 수 없습니다" in body["message"]
