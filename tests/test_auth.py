from __future__ import annotations

import base64
import hashlib
import json
import os
import shlex
import sys
import threading
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from ohbuba import auth
from ohbuba.auth import AuthError, Token

DISCOVERY = {
    "issuer": "https://auth.x.ai",
    "authorization_endpoint": "https://auth.x.ai/oauth2/auth",
    "token_endpoint": "https://auth.x.ai/oauth2/token",
    "userinfo_endpoint": "https://auth.x.ai/userinfo",
}


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_pkce_challenge_is_s256_of_verifier():
    verifier, challenge = auth.generate_pkce()
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    assert challenge == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert len(verifier) >= 43 and "=" not in verifier
    assert auth.generate_pkce()[0] != verifier


def test_authorize_url_has_required_params():
    url = auth.build_authorize_url(
        "https://auth.x.ai/oauth2/auth", redirect_uri="http://127.0.0.1:5/callback",
        challenge="CH", state="ST", nonce="NO")
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert q["response_type"] == "code" and q["client_id"] == auth.CLIENT_ID
    assert q["code_challenge"] == "CH" and q["code_challenge_method"] == "S256"
    assert q["state"] == "ST" and q["redirect_uri"] == "http://127.0.0.1:5/callback"
    assert "offline_access" in q["scope"].split() and q["referrer"] == "ohbuba"


@pytest.mark.parametrize("url", [
    "https://auth.x.ai/oauth2/token", "https://auth.x.ai:443/x"])
def test_endpoint_validation_accepts(url):
    assert auth.validate_endpoint(url, "토큰") == url


@pytest.mark.parametrize("url", [
    "http://auth.x.ai/token", "https://evil.example/token", "https://auth.x.ai.evil.com/t",
    "https://user:pw@auth.x.ai/t", "https://auth.x.ai:8443/t", None, 5, "//auth.x.ai/t"])
def test_endpoint_validation_rejects(url):
    with pytest.raises(AuthError):
        auth.validate_endpoint(url, "토큰")


def test_parse_pasted_variants():
    assert auth.parse_pasted("http://127.0.0.1:1/callback?code=A&state=S") == ("A", "S")
    assert auth.parse_pasted("?code=A&state=S") == ("A", "S")
    assert auth.parse_pasted("  RAWCODE \n") == ("RAWCODE", None)
    assert auth.parse_pasted("") == (None, None)


def test_token_roundtrip_and_private_permissions():
    assert auth.load_token() is None
    auth.save_token(Token("acc", "ref", 123, "me"))
    assert auth.load_token() == Token("acc", "ref", 123, "me")
    if sys.platform != "win32":
        assert os.stat(auth.token_path()).st_mode & 0o777 == 0o600
    assert auth.remove_token() is True and auth.remove_token() is False


def test_corrupt_token_file_is_treated_as_not_signed_in():
    auth.token_path().parent.mkdir(parents=True, exist_ok=True)
    auth.token_path().write_text("{깨짐", encoding="utf-8")
    assert auth.load_token() is None


def test_no_login_error_points_to_login_command():
    with pytest.raises(AuthError) as info:
        auth.get_access_token()
    assert "ohbuba login" in info.value.format()


def test_fresh_token_is_returned_without_network():
    auth.save_token(Token("fresh", "ref", auth.now_ms() + 3_600_000))

    def boom(_r):
        raise AssertionError("네트워크를 쓰면 안 됨")

    assert auth.get_access_token(http=_client(boom)) == "fresh"


def test_expiring_token_is_refreshed_and_saved_keeping_old_refresh_if_none_returned():
    auth.save_token(Token("old", "ref-1", auth.now_ms() + 1000, "me"))
    seen = {}

    def handler(request):
        seen["data"] = parse_qs(request.content.decode())
        seen["ver"] = request.headers["x-grok-client-version"]
        return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})

    assert auth.get_access_token(http=_client(handler)) == "new"
    assert seen["data"]["grant_type"] == ["refresh_token"] and seen["data"]["refresh_token"] == ["ref-1"]
    assert seen["data"]["client_id"] == [auth.CLIENT_ID] and seen["ver"] == auth.CLIENT_VERSION
    saved = auth.load_token()
    assert saved.access == "new" and saved.refresh == "ref-1" and saved.account_id == "me"


def test_force_refresh_ignores_freshness():
    auth.save_token(Token("old", "ref", auth.now_ms() + 3_600_000))
    h = lambda _r: httpx.Response(200, json={"access_token": "forced", "refresh_token": "ref-2"})  # noqa: E731
    assert auth.get_access_token(force_refresh=True, http=_client(h)) == "forced"
    assert auth.load_token().refresh == "ref-2"


def test_refresh_rejected_gives_login_hint_and_keeps_no_secret_in_message():
    auth.save_token(Token("SECRET-ACCESS", "SECRET-REFRESH", 0))
    h = lambda _r: httpx.Response(400, json={"error": "invalid_grant", "error_description": "만료"})  # noqa: E731
    with pytest.raises(AuthError) as info:
        auth.get_access_token(http=_client(h))
    msg = info.value.format()
    assert "ohbuba login" in msg and "invalid_grant" in msg
    assert "SECRET" not in msg


def test_expired_without_refresh_token_is_an_error():
    auth.save_token(Token("a", None, 1))
    with pytest.raises(AuthError):
        auth.get_access_token()


def test_lock_blocks_then_times_out_and_clears_stale(monkeypatch):
    lock = auth.token_path().with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("x")
    with pytest.raises(AuthError):
        with auth._lock(timeout_s=0.3):
            pass
    old = lock.stat().st_mtime - 3600
    os.utime(lock, (old, old))  # 오래된 잠금은 정리하고 진행
    with auth._lock(timeout_s=1):
        assert lock.exists()
    assert not lock.exists()


# ---- 로그인 전체 흐름(로컬 루프백 서버는 진짜, xAI 서버는 가짜)


def _login_handler(token_calls):
    def handler(request):
        path = request.url.path
        if path.endswith("openid-configuration"):
            return httpx.Response(200, json=DISCOVERY)
        if path == "/oauth2/token":
            token_calls.append(parse_qs(request.content.decode()))
            return httpx.Response(200, json={"access_token": "A1", "refresh_token": "R1", "expires_in": 3600})
        if path == "/userinfo":
            return httpx.Response(200, json={"email": "tester@example.test"})
        return httpx.Response(404)

    return handler


def _browser(state_override=None):
    """open_browser 대역: 인증 주소에서 redirect_uri와 state를 읽어 루프백 콜백을 실제로 친다."""
    def open_browser(url):
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        state = state_override or q["state"]

        def hit():
            httpx.get(q["redirect_uri"], params={"code": "CODE123", "state": state}, timeout=10)

        threading.Thread(target=hit, daemon=True).start()
        return True

    return open_browser


def test_full_login_flow_exchanges_code_with_verifier_and_stores_token():
    token_calls = []
    printed = []
    token = auth.login(print_fn=printed.append, open_browser=_browser(), timeout_s=20,
                       http=_client(_login_handler(token_calls)))
    assert token.access == "A1" and token.refresh == "R1" and token.account_id == "tester@example.test"
    data = token_calls[0]
    assert data["grant_type"] == ["authorization_code"] and data["code"] == ["CODE123"]
    assert data["client_id"] == [auth.CLIENT_ID] and len(data["code_verifier"][0]) >= 43
    assert data["redirect_uri"][0].startswith("http://127.0.0.1:")
    assert auth.load_token() == token
    assert any("https://auth.x.ai/oauth2/auth?" in line for line in printed)


def test_login_rejects_state_mismatch_and_stores_nothing():
    token_calls = []
    with pytest.raises(AuthError):
        auth.login(print_fn=lambda _s: None, open_browser=_browser(state_override="WRONG"),
                   timeout_s=20, http=_client(_login_handler(token_calls)))
    assert token_calls == [] and auth.load_token() is None


def test_login_falls_back_to_pasted_callback_when_no_browser():
    token_calls = []
    seen = {}

    def printer(text):
        seen["text"] = text

    def prompt(_msg):
        q = {k: v[0] for k, v in parse_qs(urlsplit(seen["text"].split("\n")[-1]).query).items()}
        return f"{q['redirect_uri']}?code=PASTED&state={q['state']}"

    token = auth.login(print_fn=printer, prompt_fn=prompt, open_browser=lambda _u: False,
                       timeout_s=5, http=_client(_login_handler(token_calls)))
    assert token_calls[0]["code"] == ["PASTED"] and token.access == "A1"


def test_login_rejects_untrusted_discovery():
    bad = dict(DISCOVERY, token_endpoint="https://evil.example/token")

    def handler(_r):
        return httpx.Response(200, json=bad)

    with pytest.raises(AuthError):
        auth.login(print_fn=lambda _s: None, open_browser=lambda _u: False, timeout_s=1,
                   http=_client(handler))


def test_token_values_never_appear_in_json_dump_of_errors():
    err = AuthError("w", "y", "n")
    assert "A1" not in json.dumps(err.format())


# ---- 웹 화면 로그인(WebLogin): 콜백 서버는 진짜, xAI 서버는 가짜


def _wait_state(login, want, seconds=15):
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if login.status()["state"] in want:
            return login.status()
        time.sleep(0.05)
    return login.status()


def _hit(url, **override):
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    params = {"code": "WEBCODE", "state": q["state"], **override}
    return httpx.get(q["redirect_uri"], params=params, timeout=10)


def test_web_login_gives_url_then_stores_token_after_callback():
    calls = []
    login = auth.WebLogin(timeout_s=20, http_factory=lambda: _client(_login_handler(calls)))
    url = login.start()
    assert url.startswith("https://auth.x.ai/oauth2/auth?") and login.status() == {"state": "waiting", "error": None}
    assert login.start() == url  # 기다리는 중에 다시 누르면 같은 주소(콜백 서버를 또 열지 않는다)
    page = _hit(url)
    assert "어부바 화면" in page.text  # 터미널이 아니라 화면으로 돌아가라고 안내한다
    assert _wait_state(login, {"done", "error"}) == {"state": "done", "error": None}
    assert auth.load_token().access == "A1" and calls[0]["code"] == ["WEBCODE"]
    assert "A1" not in json.dumps(login.status())


def test_web_login_rejects_wrong_state_and_stores_nothing():
    calls = []
    login = auth.WebLogin(timeout_s=20, http_factory=lambda: _client(_login_handler(calls)))
    url = login.start()
    _hit(url, state="WRONG")
    status = _wait_state(login, {"done", "error"})
    assert status["state"] == "error" and calls == [] and auth.load_token() is None


def test_web_login_cancel_stops_waiting_and_can_start_again():
    login = auth.WebLogin(timeout_s=20, http_factory=lambda: _client(_login_handler([])))
    first = login.start()
    login.cancel()
    assert login.status()["state"] == "cancelled"
    second = login.start()
    assert second != first and login.status()["state"] == "waiting"
    login.cancel()


def test_web_login_times_out_with_a_retry_message():
    login = auth.WebLogin(timeout_s=0.5, http_factory=lambda: _client(_login_handler([])))
    login.start()
    status = _wait_state(login, {"error"}, seconds=10)
    assert status["state"] == "error" and "다시 시도" in status["error"]


def test_web_login_start_fails_cleanly_when_discovery_is_untrusted():
    bad = dict(DISCOVERY, token_endpoint="https://evil.example/token")
    login = auth.WebLogin(http_factory=lambda: _client(lambda _r: httpx.Response(200, json=bad)))
    with pytest.raises(AuthError):
        login.start()
    assert login.status()["state"] == "idle"


# ---- 처음 사용자: 로그인 명령 안내 ----
def _fake_install(tmp_path, monkeypatch, *dirs, exe="ohbuba", windows=False):
    bindir = tmp_path.joinpath(*dirs)
    bindir.mkdir(parents=True)
    (bindir / exe).write_text("#!/bin/sh\n")
    monkeypatch.setattr(auth.sys, "executable", str(bindir / "python"))
    monkeypatch.setattr(auth.shutil, "which", lambda name: None)
    monkeypatch.setattr(auth, "_IS_WINDOWS", windows)  # 운영체제별 모양을 어느 OS에서든 시험한다
    return bindir


@pytest.mark.skipif(os.name == "nt", reason="맥·리눅스 경로 모양 시험(Windows 모양은 아래 시험이 본다)")
def test_login_command_uses_full_path_when_ohbuba_is_not_on_path(tmp_path, monkeypatch):
    """가상환경을 켜지 않은 새 터미널에서는 `ohbuba`가 없다. 안내는 칠 수 있는 전체 경로여야 한다."""
    bindir = _fake_install(tmp_path, monkeypatch, "my venv", "bin")
    cmd = auth.login_command()
    assert cmd == f"{shlex.quote(str(bindir / 'ohbuba'))} login"  # 공백이 든 경로는 따옴표로 감싼다
    assert cmd in auth._login_hint()


def test_login_command_is_plain_when_on_path_or_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(auth.shutil, "which", lambda name: "/usr/local/bin/ohbuba")
    assert auth.login_command() == "ohbuba login"
    monkeypatch.setattr(auth.shutil, "which", lambda name: None)
    monkeypatch.setattr(auth.sys, "executable", str(tmp_path / "bin" / "python"))  # 옆에 ohbuba가 없으면 그대로
    assert auth.login_command() == "ohbuba login"


@pytest.mark.skipif(os.name == "nt", reason="맥·리눅스 경로 모양 시험(Windows 모양은 아래 시험이 본다)")
def test_login_command_keeps_korean_path_unquoted(tmp_path, monkeypatch):
    bindir = _fake_install(tmp_path, monkeypatch, "ohbuba-시험", "bin")
    assert auth.login_command() == f"{bindir / 'ohbuba'} login"


@pytest.mark.skipif(os.name == "nt", reason="맥·리눅스 경로 모양 시험(Windows 모양은 아래 시험이 본다)")
def test_login_command_shortens_home_to_tilde(tmp_path, monkeypatch):
    """안내 문구는 Telegram으로도 간다. 사용자 이름이 든 홈 경로 대신 ~로 쓴다."""
    bindir = _fake_install(tmp_path, monkeypatch, "proj", ".venv", "bin")
    monkeypatch.setattr(auth.Path, "home", classmethod(lambda cls: tmp_path))
    expected = "~" + str(bindir / "ohbuba")[len(str(tmp_path)):]
    assert auth.login_command() == f"{expected} login"


def test_login_command_on_windows_uses_exe_without_tilde(tmp_path, monkeypatch):
    bindir = _fake_install(tmp_path, monkeypatch, "proj", "Scripts", exe="ohbuba.exe", windows=True)
    monkeypatch.setattr(auth.Path, "home", classmethod(lambda cls: tmp_path))
    assert auth.login_command() == f"{bindir / 'ohbuba.exe'} login"  # ~로 줄이지 않는다
    spaced = _fake_install(tmp_path, monkeypatch, "my proj", "Scripts", exe="ohbuba.exe", windows=True)
    assert auth.login_command() == f'"{spaced / "ohbuba.exe"}" login'
