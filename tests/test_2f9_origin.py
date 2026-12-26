"""2F-9: CSRF 값이 없는 쓰기 경로도 Origin·Host·세션 쿠키 검사로 막히는지 8개 조합으로 확인한다.

세션 쿠키는 SameSite=Strict지만 SameSite는 포트를 구분하지 않으므로(127.0.0.1의 다른 포트 = 같은 사이트),
Origin을 포트까지 비교하는지가 핵심이다. 거부된 요청은 본문을 읽지도, 값을 바꾸지도 않아야 한다.
"""

from __future__ import annotations

import http.client
import json

import pytest

from test_web import Rig

SECRET_TEXT = "2f9-message-body-marker"
SECRET_CSRF = "2f9-csrf-marker"

# server.py do_POST의 모든 경로(1단계 표). 앞의 9개는 CSRF가 없는 경로, 뒤는 2F-8 등에서 CSRF를 넣은 경로
POST_PATHS = ["/message", "/approve", "/unstage", "/stop", "/command", "/upload", "/api/memory", "/settings",
              "/api/conversations",
              "/api/schedules", "/api/skills", "/api/tools", "/api/apps", "/api/model", "/api/config", "/api/approvals/rules",
              "/api/approvals/preset", "/api/approvals/auto", "/api/approvals/level",
              "/api/connect/telegram/token", "/api/connect/telegram/pairing", "/api/connect/telegram/users/remove",
              "/api/connect/telegram/unlock", "/api/connect/telegram/reconnect", "/api/connect/web/lan",
              "/api/connect/web/port", "/api/connect/disconnect", "/api/connect/restart",
              "/api/workbench"]

GATE_ERRORS = {"허용되지 않은 Host입니다", "같은 출처의 요청만 받습니다"}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # 실제 ~/.ohbuba를 건드리지 않는다
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    r = Rig()
    r.login()
    r.calls = []  # 값이 바뀔 수 있는 모든 입구에서 부름을 적는다
    r.denied = []

    def recorder(name, result):
        def fn(*args, **kwargs):
            r.calls.append(name)
            return result
        return fn

    a = r.adapter
    a.post_message = recorder("post_message", "queued")
    a.respond = recorder("respond", {"result": "ok"})
    a.unstage = recorder("unstage", None)
    a.stage_path = recorder("stage_path", tmp_path / "staged")
    r.gw.request_stop = recorder("request_stop", 0)
    r.gw.note_choice = recorder("note_choice", None)
    a.memory_fn = recorder("memory_fn", {"ok": True})
    a.schedule_fn = recorder("schedule_fn", (200, {}))
    for name in ("history_fn", "skills_fn", "tools_fn", "approvals_fn", "model_fn", "workbench_fn", "apps_write_fn"):
        setattr(a, name, recorder(name, (200, {})))
    handler = r.server._httpd.RequestHandlerClass
    for name in ("_body", "_upload"):  # 문지기를 지나야만 본문을 읽는다. 읽었다면 처리기가 값을 바꿀 수 있었다는 뜻
        original = getattr(handler, name)

        def wrapped(self, _original=original, _name=name):
            r.calls.append(_name)
            return _original(self)
        monkeypatch.setattr(handler, name, wrapped)
    monkeypatch.setattr(r.server, "_record", lambda detail: r.denied.append(detail))
    yield r
    r.close()


def send(rig, method, path, *, host, origin, cookie=True, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", rig.port, timeout=5)
    headers = {"Host": host, "Content-Type": "application/json"}
    if origin is not None:
        headers["Origin"] = origin
    if cookie:
        headers["Cookie"] = f"ohbuba_session={rig.cookie}"
    if path == "/upload":
        headers["X-File-Name"] = "a.txt"
    # GET에 본문을 붙이면 서버가 읽지 않고 닫아 Windows에서 응답 전에 연결이 끊길 수 있다(WinError 10053)
    data = None if method == "GET" else json.dumps(body if body is not None else {
        "text": SECRET_TEXT, "csrf": SECRET_CSRF, "card_id": "c1", "approved": True, "op": "delete", "id": "x",
        "profile": "general", "new": True}).encode()
    conn.request(method, path, body=data, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, raw


def cases(port):
    same = f"127.0.0.1:{port}"
    return {
        1: dict(host=same, origin=f"http://{same}"),
        2: dict(host=same, origin=f"http://127.0.0.1:{port + 1}"),
        3: dict(host=same, origin="http://evil.example"),
        4: dict(host=same, origin="null"),
        "5a": dict(host=same, origin=f"http://localhost:{port}"),
        "5b": dict(host=f"localhost:{port}", origin=f"http://{same}"),
        6: dict(host=same, origin=None),
        7: dict(host=f"evil.example:{port}", origin=f"http://evil.example:{port}"),  # 이름 재바인딩: Origin과 Host가 같다
        8: dict(host=same, origin=f"http://{same}", cookie=False),
    }


def assert_no_leak(rig, raw):
    for secret in (rig.cookie, SECRET_TEXT, SECRET_CSRF):
        assert secret not in raw.decode(errors="replace")
        assert all(secret not in d for d in rig.denied)


@pytest.mark.parametrize("path", POST_PATHS)
def test_same_origin_post_passes_the_gate(rig, path):
    status, raw = send(rig, "POST", path, **cases(rig.port)[1])
    assert status != 401
    assert json.loads(raw).get("error") not in GATE_ERRORS
    assert "_body" in rig.calls or "_upload" in rig.calls


@pytest.mark.parametrize("case", [2, 3, 4, 7])
@pytest.mark.parametrize("path", POST_PATHS)
def test_cross_origin_and_rebinding_posts_are_refused_without_changes(rig, path, case):
    status, raw = send(rig, "POST", path, **cases(rig.port)[case])
    assert status == 403
    assert json.loads(raw)["error"] in GATE_ERRORS
    assert rig.calls == []
    assert_no_leak(rig, raw)


@pytest.mark.parametrize("path", POST_PATHS)
def test_post_without_session_cookie_is_refused_without_changes(rig, path):
    status, raw = send(rig, "POST", path, **cases(rig.port)[8])
    assert status == 401
    assert rig.calls == []
    assert_no_leak(rig, raw)


@pytest.mark.parametrize("case", ["5a", "5b", 6])
@pytest.mark.parametrize("path", POST_PATHS)
def test_current_behavior_localhost_vs_ip_and_missing_origin(rig, path, case):
    """5·6번은 사용자 결정 사항이라 고치지 않는다. 지금은 셋 다 거부한다(바뀌면 이 시험과 보고서를 함께 고친다)."""
    status, raw = send(rig, "POST", path, **cases(rig.port)[case])
    assert status == 403 and json.loads(raw)["error"] == "같은 출처의 요청만 받습니다"
    assert rig.calls == []
    assert_no_leak(rig, raw)


@pytest.mark.parametrize("op", ["rename", "pin", "delete", "restore", "purge", "empty_trash", "continue", "new",
                                "reindex"])
def test_get_conversations_only_reads(rig, op):
    """GET에는 Origin 검사가 없다(브라우저가 같은 출처 GET에 Origin을 보내지 않는다). 그래서 같은 사이트의 다른 포트
    페이지가 <img src=...>로 보낸 GET이 대화를 지우거나 바꿀 수 없어야 한다. 바꾸기는 Origin을 보는 POST로만 한다."""
    seen = []
    rig.adapter.history_fn = lambda o, data, local: (seen.append(o), (200, {}))[1]
    status, _ = send(rig, "GET", f"/api/conversations?op={op}&id=x", host=f"127.0.0.1:{rig.port}",
                     origin=f"http://127.0.0.1:{rig.port + 1}")
    assert status == 200
    assert seen == ["list"]
