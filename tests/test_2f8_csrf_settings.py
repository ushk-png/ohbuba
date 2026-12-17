"""2F-8 R2: 설정 저장(/api/config)과 승인 설정(/api/approvals/*)의 값을 바꾸는 요청은 /api/model처럼 세션에 묶인
CSRF 값을 확인한다. 없거나 틀리면 403이고 값은 바뀌지 않는다. 원격 거부·세션 확인은 그대로다.

임시 HOME(conftest), 가짜 모델, 이 시험이 띄운 웹 서버만 쓴다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from ohbuba import config_store
from ohbuba.config import load_config

APP_JS = Path("src/ohbuba/gateway/web/static/app.js").read_text(encoding="utf-8")
STATE_ROUTES = ("/api/config", "/api/approvals/rules", "/api/approvals/preset", "/api/approvals/auto",
                "/api/approvals/level")


@pytest.fixture
def stack(tmp_path, ohbuba_home, monkeypatch):
    from test_usability import _close, _stack

    s = _stack(tmp_path, ohbuba_home, [], monkeypatch, telegram=False)
    s.token = json.loads(s.req("GET", "/api/connections")[1])["csrf"]
    yield s
    _close(s)


def _post(s, path, body, csrf):
    if csrf is not None:
        body = {**body, "csrf": csrf}
    resp, raw = s.req("POST", path, body)
    return resp.status, raw.decode("utf-8")


def _details_open() -> bool:
    return bool(load_config().raw.get("ui", {}).get("details_always_open"))


def _denied_details(s) -> str:
    return "\n".join(str(r["detail"]) for r in s.audit.rows("denial"))


@pytest.mark.parametrize("csrf", [None, "wrong-value", ""])
def test_r2_config_save_without_or_with_a_wrong_csrf_is_refused_and_nothing_changes(stack, csrf):
    before = _details_open()
    status, text = _post(stack, "/api/config", {"changes": {"ui.details_always_open": not before}}, csrf)
    assert status == 403 and _details_open() == before
    for secret in (stack.token, stack.cookie.split("=", 1)[1], "details_always_open"):
        assert secret not in text and secret not in _denied_details(stack)  # 거부 글·기록에 값이 없다


def test_r2_config_save_with_the_right_csrf_still_saves_and_still_checks_ranges(stack):
    before = _details_open()
    status, _ = _post(stack, "/api/config", {"changes": {"ui.details_always_open": not before}}, stack.token)
    assert status == 200 and _details_open() is (not before)
    status, _ = _post(stack, "/api/config", {"changes": {"approvals.mode": "bogus"}}, stack.token)
    assert status == 400  # 범위 검사는 그대로
    assert load_config().raw.get("approvals", {}).get("mode") != "bogus"


@pytest.mark.parametrize("csrf", [None, "wrong-value"])
def test_r2_approval_writes_without_a_valid_csrf_are_refused_and_nothing_changes(stack, csrf, tmp_path):
    rules = stack.kernel._rules
    rules.add("session", "shell_run", "shell", "a", "medium", str(tmp_path / "ws"))
    gw = stack.gateway
    assert _post(stack, "/api/approvals/level", {"mode": "medium_up", "save_default": True}, csrf)[0] == 403
    assert gw.approval_mode == "high_only" and "mode" not in config_store.read_raw(config_store.config_file()).get("approvals", {})
    assert _post(stack, "/api/approvals/preset", {"preset": "read"}, csrf)[0] == 403 and gw.scope_preset == ""
    assert _post(stack, "/api/approvals/auto", {"confirm": True}, csrf)[0] == 403 and gw.approval_mode == "high_only"
    assert _post(stack, "/api/approvals/rules", {"op": "clear", "count": rules.count()}, csrf)[0] == 403
    assert rules.count() == 1


def test_r2_approval_writes_with_the_right_csrf_still_work(stack):
    gw = stack.gateway
    assert _post(stack, "/api/approvals/level", {"mode": "medium_up"}, stack.token)[0] == 200
    assert gw.approval_mode == "medium_up"
    assert _post(stack, "/api/approvals/preset", {"preset": "read"}, stack.token)[0] == 200 and gw.scope_preset == "read"
    assert _post(stack, "/api/approvals/auto", {"confirm": True}, stack.token)[0] == 200 and gw.approval_mode == "auto"
    assert _post(stack, "/api/approvals/level", {"mode": "off_auto"}, stack.token)[0] == 200
    assert gw.approval_mode != "auto"


def test_r2_remote_and_sessionless_requests_are_refused_even_with_the_right_csrf(stack, monkeypatch):
    import ohbuba.gateway.web.server as web_server

    good = stack.token
    cookie, stack.cookie = stack.cookie, None
    for path in STATE_ROUTES:  # 세션 없는 요청
        assert _post(stack, path, {"changes": {"ui.details_always_open": True}, "mode": "medium_up"}, good)[0] == 401
    stack.cookie = cookie
    monkeypatch.setattr(web_server, "is_loopback", lambda client: False)  # 원격 요청
    before = _details_open()
    assert _post(stack, "/api/config", {"changes": {"ui.details_always_open": not before}}, good)[0] == 403
    assert _post(stack, "/api/approvals/level", {"mode": "medium_up"}, good)[0] == 403
    assert _post(stack, "/api/approvals/preset", {"preset": "read"}, good)[0] == 403
    assert _post(stack, "/api/approvals/auto", {"confirm": True}, good)[0] == 403
    assert _post(stack, "/api/approvals/rules", {"op": "clear", "count": 0}, good)[0] == 403
    assert _details_open() == before and stack.gateway.approval_mode == "high_only" and stack.gateway.scope_preset == ""


def test_r2_screen_code_sends_the_csrf_value_on_every_settings_and_approval_write():
    """정적 확인(Node 가짜 DOM 없음): 이 경로들은 모두 connectPost로 부르고, connectPost는 CSRF를 먼저 받아 실어 보낸다."""
    calls = re.findall(r'(\w+)\("(/api/(?:config|approvals/(?:rules|preset|auto|level)))"\s*,', APP_JS)
    assert calls and {path for _, path in calls} == set(STATE_ROUTES)
    assert {fn for fn, _ in calls} == {"connectPost"}  # 본문을 실어 보내는(값을 바꾸는) 호출은 모두 connectPost
    body = APP_JS[APP_JS.index("function connectPost("):]
    body = body[:body.index("\n  }\n") + 4]
    assert "body.csrf = csrf" in body
    assert 'api("/api/connections")' in body  # 아직 CSRF를 받지 않았으면 먼저 받는다(/api/model [적용]과 같은 방식)
