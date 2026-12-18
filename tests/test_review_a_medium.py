"""점검 A 보안 '중간'·'낮음' 항목(S6 원격 세션 만료, S4 전달 머리글, S5 말 명령 근거, S10 셸 환경, git_show 민감 파일, S7 Windows).

가짜 시계·임시 HOME·가짜 모델만 쓴다. 실제 ~/.ohbuba, 실행 중인 서버, 바깥 네트워크는 건드리지 않는다.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from fakes import FakeClock
from ohbuba.gateway.web import server as web_server
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.gateway.web.server import WebServer
from test_web import Rig


@pytest.fixture(autouse=True)
def temp_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


# ---------------------------------------------------------------- S6 원격 세션의 유휴 만료
@pytest.fixture
def lan_rig():
    r = Rig(lan=True)
    yield r
    r.close()


def _lan(rig: Rig, path: str, cookie):
    return rig.req("GET", path, host=f"192.168.0.7:{rig.port}", cookie=cookie)


def test_s6_remote_session_expires_after_idle_time_and_each_request_refreshes_it(lan_rig, monkeypatch):
    monkeypatch.setattr(web_server, "is_loopback", lambda addr: False)  # 같은 와이파이의 폰에서 연다
    resp, _ = _lan(lan_rig, f"/?token={lan_rig.server.token}", None)
    assert resp.status == 302
    cookie = resp.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]
    idle = web_server.REMOTE_IDLE_SEC
    lan_rig.clock.advance(idle - 60)
    assert _lan(lan_rig, "/api/state", cookie)[0].status == 200  # 쓰는 동안은 이어진다
    lan_rig.clock.advance(idle - 60)  # 마지막 요청부터 다시 센다
    assert _lan(lan_rig, "/api/state", cookie)[0].status == 200
    lan_rig.clock.advance(idle + 1)  # 요청 없이 12시간이 지나면 끝난다
    resp, raw = _lan(lan_rig, "/api/state", cookie)
    assert resp.status == 401 and "토큰이 필요합니다" in json.loads(raw)["error"]  # 쿠키가 없을 때와 같은 응답
    resp, page = _lan(lan_rig, "/", cookie)
    assert resp.status == 401 and resp.getheader("Content-Type").startswith("text/html")
    assert "폰에서 열기" in page.decode() and resp.getheader("Set-Cookie") is None
    assert not lan_rig.server.has_session(cookie)


def test_s6_this_computer_session_does_not_expire(lan_rig):
    lan_rig.login()  # 이 컴퓨터(loopback)에서 토큰으로 연 화면
    lan_rig.clock.advance(30 * 24 * 3600)
    assert lan_rig.req("GET", "/api/state")[0].status == 200
    auto, _ = lan_rig.req("GET", "/", cookie=None)  # 토큰 없이 받은 쿠키도 그대로
    value = auto.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]
    lan_rig.clock.advance(30 * 24 * 3600)
    assert lan_rig.req("GET", "/api/state", cookie=value)[0].status == 200


def test_s6_persisted_sessions_carry_last_seen_and_expired_ones_are_not_restored(tmp_path):
    clock = FakeClock()
    sess = tmp_path / "web-sessions.json"
    first = WebServer(WebAdapter(), port=0, clock=clock, session_file=sess)
    remote = first.try_token("192.168.0.9", first.token)
    local = first.new_session()
    entries = json.loads(sess.read_text())
    seen = {e["hash"]: e["seen"] for e in entries}
    assert seen[hashlib.sha256(remote.encode()).hexdigest()] == clock.time()  # 원격은 마지막 사용 시각을 남긴다
    assert seen[hashlib.sha256(local.encode()).hexdigest()] is None  # 이 컴퓨터 세션은 만료가 없다
    assert remote not in sess.read_text() and local not in sess.read_text()  # 원본 값은 저장하지 않는다

    clock.advance(web_server.REMOTE_IDLE_SEC - 60)
    second = WebServer(WebAdapter(), port=0, clock=clock, session_file=sess)  # 재시작: 아직 유효
    assert second.has_session(remote) and second.has_session(local)
    clock.advance(web_server.REMOTE_IDLE_SEC - 60)  # 재시작 뒤의 요청도 마지막 사용 시각을 새로 고친다
    third = WebServer(WebAdapter(), port=0, clock=clock, session_file=sess)
    assert third.has_session(remote)
    clock.advance(web_server.REMOTE_IDLE_SEC + 1)
    fourth = WebServer(WebAdapter(), port=0, clock=clock, session_file=sess)  # 만료된 원격 세션은 되살리지 않는다
    assert not fourth.has_session(remote) and fourth.has_session(local)


def test_s6_old_session_file_without_times_gets_the_idle_limit_from_now(tmp_path):
    clock = FakeClock()
    sess = tmp_path / "web-sessions.json"
    old = "legacy-cookie-value"
    sess.write_text(json.dumps([hashlib.sha256(old.encode()).hexdigest()]))  # 시각이 없던 옛 형식
    server = WebServer(WebAdapter(), port=0, clock=clock, session_file=sess)
    assert server.has_session(old)  # 바로 끊지는 않는다
    clock.advance(web_server.REMOTE_IDLE_SEC + 1)
    assert not WebServer(WebAdapter(), port=0, clock=clock, session_file=sess).has_session(old)
