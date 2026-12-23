"""중계가 401·403 거절 뒤 본문을 비우고 닫는다(안 읽은 본문이 남은 채 닫으면 클라이언트가 응답을 못 읽는다)."""

from __future__ import annotations

import http.client
import json

import pytest

from ohbuba.apps import relay as relay_mod
from ohbuba.apps.relay import BODY_MAX, Relay, RelayAnswer
from ohbuba.apps.store import AppStore

MARKER = "DRAIN-MARKER-9f3a"


@pytest.fixture
def rig(tmp_path):
    calls = []

    def backend(*a):
        calls.append(a)
        return RelayAnswer("ok", 1, 1)

    r = Relay(AppStore(tmp_path / "home"), backend, port=0, daily_requests=0, daily_tokens=0)
    r.start()
    r.calls = calls
    yield r
    r.stop()


def _send(relay, body: bytes, *, key=None, host=None, length=None):
    conn = http.client.HTTPConnection("127.0.0.1", relay.port, timeout=10)
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if host:
        headers["Host"] = host
    if length is not None:
        headers["Content-Length"] = str(length)
    try:
        conn.request("POST", "/v1/chat/completions", body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8")
    finally:
        conn.close()


def _body(size: int) -> bytes:
    head = b'{"messages":[{"role":"user","content":"' + MARKER.encode()
    tail = b'"}]}'
    return head + b"a" * (size - len(head) - len(tail)) + tail


def test_wrong_key_with_body_at_the_limit_gets_401_every_time(rig):
    body = _body(BODY_MAX)
    assert len(body) == BODY_MAX
    for _ in range(12):  # 고치기 전에는 거의 매번 연결이 끊겼다
        assert _send(rig, body, key="ohapp_wrong")[0] == 401


def test_wrong_host_with_big_body_gets_403(rig):
    key = rig.issue("fake", "m")
    for _ in range(6):
        assert _send(rig, _body(BODY_MAX), key=key, host="evil.example")[0] == 403


def test_reject_responses_are_unchanged(rig):
    small = _send(rig, b'{"messages":[]}', key="ohapp_wrong")
    big = _send(rig, _body(BODY_MAX), key="ohapp_wrong")
    expected = json.dumps({"error": {"message": "키가 없거나 맞지 않습니다", "type": "Unauthorized"}}, ensure_ascii=False)
    assert small == (401, expected) and big == (401, expected)
    key = rig.issue("fake", "m")
    status, text = _send(rig, b"{}", key=key, host="evil.example")
    assert status == 403 and json.loads(text)["error"]["message"] == "127.0.0.1에서만 받습니다"


def test_over_limit_is_not_read_and_the_server_stays_up(rig):
    key = rig.issue("fake", "m")
    # 상한 초과 길이 + 올바른 키: 기존대로 본문을 읽지 않고 413
    conn = http.client.HTTPConnection("127.0.0.1", rig.port, timeout=10)
    conn.putrequest("POST", "/v1/chat/completions")
    conn.putheader("Authorization", "Bearer " + key)
    conn.putheader("Content-Length", str(BODY_MAX + 1))
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()
    # 상한 초과 길이 + 잘못된 키: 읽지 않고 401 뒤 바로 닫는다(오래 붙잡지 않는다)
    conn = http.client.HTTPConnection("127.0.0.1", rig.port, timeout=10)
    conn.putrequest("POST", "/v1/chat/completions")
    conn.putheader("Authorization", "Bearer ohapp_wrong")
    conn.putheader("Content-Length", str(BODY_MAX + 1))
    conn.endheaders()
    assert conn.getresponse().status == 401
    conn.close()
    for bad in ("abc", "-5"):  # 비정상 Content-Length도 읽지 않는다
        assert _send(rig, b"", key="ohapp_wrong", length=bad)[0] == 401
    assert _send(rig, b'{"messages":[{"role":"user","content":"hi"}]}', key=key)[0] == 200  # 서버는 계속 일한다


def test_drain_waits_only_for_the_timeout_when_the_body_never_comes(rig, monkeypatch):
    monkeypatch.setattr(relay_mod, "DRAIN_TIMEOUT", 0.3)
    conn = http.client.HTTPConnection("127.0.0.1", rig.port, timeout=10)
    conn.putrequest("POST", "/v1/chat/completions")
    conn.putheader("Authorization", "Bearer ohapp_wrong")
    conn.putheader("Content-Length", "1000")  # 본문은 보내지 않는다
    conn.endheaders()
    assert conn.getresponse().status == 401
    conn.close()
    key = rig.issue("fake", "m")
    assert _send(rig, b'{"messages":[{"role":"user","content":"hi"}]}', key=key)[0] == 200


def test_drained_body_is_not_kept_anywhere(rig, tmp_path, monkeypatch):
    monkeypatch.setattr(relay_mod.BaseHTTPRequestHandler, "log_message", lambda *a, **k: pytest.fail("로그를 남김"))
    assert _send(rig, _body(BODY_MAX), key="ohapp_wrong")[0] == 401
    assert rig.calls == []  # 모델 호출 없음
    assert rig.store.usage_today("fake") == {"requests": 0, "tokens": 0}
    for p in tmp_path.rglob("*"):
        if p.is_file():
            assert MARKER not in p.read_bytes().decode("utf-8", "ignore"), p.name
