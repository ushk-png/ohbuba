"""2F-1 신뢰성·보안 소수정(지시서 Rev 2.17): 항목마다 시험 하나(A1~A9). 가짜 모델과 격리 환경만 쓴다."""

from __future__ import annotations

import argparse
import http.client
import io
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

from fakes import FakeClock, make_rig
from ohbuba.channel_commands import channel_commands
from ohbuba.config import load_config
from ohbuba.gateway.base import ChannelAdapter
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.events import PROGRESS, USER_MESSAGE, Event
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities, SecurityDecl
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.gateway.web.run import run_web
from ohbuba.gateway.web.server import COOKIE, WebServer
from ohbuba.models.fake import text_response
from ohbuba.safety import secrets as secrets_mod
from ohbuba.tools import shell_run as shell_mod
from ohbuba.tools.base import ToolEnv, ToolLimits, ToolRegistry
from ohbuba.tools.workspace import Workspace

LOCAL = SecurityDecl("high", "low", True)
PY = f'"{sys.executable}"' if os.name != "nt" else f"& '{sys.executable}'"
SECRET = "s3cr3t-" + "Zq8Wn2Lp" * 3  # 가림 목록에 등록하는 가짜 비밀(실제 값 아님)


def wait_for(check, what, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"시간 안에 일어나지 않음: {what}")


class Channel(ChannelAdapter):
    def __init__(self) -> None:
        self.sent: list[Event] = []

    def send(self, event: Event) -> None:
        self.sent.append(event)

    def present_approval(self, view):
        return None

    def close_approval(self, card_id, outcome):
        pass

    def notices(self) -> list[str]:
        return [str(e.payload.get("text")) for e in self.sent if e.kind == PROGRESS]


def gateway_with_channel() -> tuple[Gateway, Channel]:
    gw = Gateway(clock=FakeClock(), policy=ApprovalPolicy())
    ch = Channel()
    gw.connect("a", ch, security=LOCAL, capabilities=Capabilities(approval_buttons=True))
    return gw, ch


def msg(text: str) -> Event:
    return Event(USER_MESSAGE, "s", "a", "u1", {"text": text})


# ------------------------------------------------------------------ A1 /중지가 대기 메시지를 비운다
def test_a1_stop_cancels_waiting_messages_and_later_message_still_runs():
    gw, ch = gateway_with_channel()
    stop = next(c for c in channel_commands(gw, kernel=None) if c.name == "중지")
    ran: list[tuple[str, bool]] = []

    def handler(task) -> None:
        if task.text == "a":
            assert gw.submit(msg("b")) == "queued" and gw.submit(msg("c")) == "queued"
            stop("", channel="a", user_id="u1")
            assert gw.stop_requested is True  # 커널은 다음 호출 전에 이 표시를 보고 a를 멈춘다
            assert gw.submit(msg("d")) in ("queued", "run")  # 중지 뒤에 온 메시지는 지우지 않는다
        ran.append((task.text, gw.stop_requested))

    assert gw.submit(msg("a")) == "run"
    gw.run_pending(handler)
    assert [t for t, _ in ran] == ["a", "d"]  # b, c는 실행되지 않는다
    assert dict(ran)["d"] is False  # 중지가 d까지 새어 나가지 않는다
    assert any("대기 중이던 2개를 취소했습니다" in n for n in ch.notices())
    assert gw.queue.running is None and gw.queue.waiting() == 0


# ------------------------------------------------------------------ A2 예외 격리
@pytest.mark.serial  # 웹 화면이 8초 안에 켜져야 한다. macOS 병렬 실행에선 이름 조회가 겹쳐 늦어진다
def test_a2_handler_exception_fails_only_that_task_and_web_loop_keeps_running(tmp_path, monkeypatch):
    secrets_mod.add_known(SECRET)
    config = load_config()
    gw = Gateway(policy=config.approval_policy())
    rig = make_rig(tmp_path, [], config=config, approver=gw)
    queued_next = threading.Event()
    seen: list[str] = []

    def fake_command(text, *args, **kwargs):  # 커널 처리의 try 밖(명령 처리)에서 난 예외를 흉내 낸다
        seen.append(text)
        if text == "/boom":
            queued_next.wait(5)
            raise ValueError(f"고장 {SECRET}")
        return "다음 작업 처리됨"

    monkeypatch.setattr("ohbuba.gateway.web.run.handle_command", fake_command)
    out, err, stop = io.StringIO(), io.StringIO(), threading.Event()
    ns = argparse.Namespace(lan=False, port=0, config=None, config_sub=None)
    thread = threading.Thread(target=lambda: run_web(ns, config, gw, rig.kernel, rig.observer, rig.audit, rig.session,
                                                     out, err, until=stop), daemon=True)
    thread.start()
    try:
        wait_for(lambda: re.search(r"웹 화면이 켜졌습니다", out.getvalue()), "웹 화면 시작")
        web = gw._adapters["web"]
        assert gw.submit(Event(USER_MESSAGE, "s", "web", "web-local", {"text": "/boom"})) == "run"
        wait_for(lambda: seen, "첫 작업 시작")
        assert gw.submit(Event(USER_MESSAGE, "s", "web", "web-local", {"text": "/after"})) == "queued"
        queued_next.set()

        def texts():
            return [str(i.get("text", "")) for i in web.history(local=True)["items"]]

        wait_for(lambda: "다음 작업 처리됨" in texts(), "다음 대기 작업 실행")
        assert thread.is_alive()  # 서버가 계속 동작한다
        assert any("내부 오류로 이 작업을 끝냈습니다" in t for t in texts())
        assert gw.queue.running is None and gw.queue.waiting() == 0  # '실행 중'이 남지 않는다
        assert "ValueError" in err.getvalue() and SECRET not in err.getvalue()  # 로그에는 가린 내용만
    finally:
        stop.set()
        queued_next.set()
        thread.join(10)
        secrets_mod.clear_known()

    gw2, _ = gateway_with_channel()  # KeyboardInterrupt(재시작·종료)는 지금처럼 위로 올라가 끝낸다
    gw2.submit(msg("x"))
    with pytest.raises(KeyboardInterrupt):
        gw2.run_pending(lambda task: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert gw2.queue.running is None


# ------------------------------------------------------------------ A3 셸 종료 대기와 출력 상한
ESCAPE = """
import subprocess, sys, time
if sys.argv[1:] == ["middle"]:  # 중간 프로세스: 자식을 떼어 놓고 바로 끝난다(Windows의 /T 트리 종료에서도 빠짐)
    kw = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" \\
        else {"start_new_session": True}
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], stdout=sys.stdout,
                             stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, **kw)
    print("CHILD", child.pid, flush=True)
else:
    subprocess.run([sys.executable, __file__, "middle"], stdout=sys.stdout)
    time.sleep(30)
"""


def run_shell(root, **args):
    env = ToolEnv(Workspace([root]), ToolLimits())
    return ToolRegistry([shell_mod.ShellRun()]).execute("shell_run", json.dumps(args), env)


def test_a3_kill_wait_is_bounded_and_output_cap_stops_the_command(tmp_path, monkeypatch):
    (tmp_path / "escape.py").write_text(ESCAPE, encoding="utf-8")
    start = time.monotonic()
    r = run_shell(tmp_path, command=f"{PY} escape.py", timeout_sec=2)
    elapsed = time.monotonic() - start
    found = re.search(r"CHILD (\d+)", r.text)
    if found:  # 시험이 띄운 자손만 정리한다
        pid = int(found.group(1))
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    assert found, r.text
    assert elapsed < 14, elapsed  # 파이프를 쥔 자손이 20초 더 살아도 짧은 종료 대기 뒤 돌아온다
    assert not r.ok and "시간 초과" in r.text and "종료 대기 시간 초과" in r.text

    monkeypatch.setattr(shell_mod, "READ_CAP_BYTES", 300_000, raising=False)  # 시험을 가볍게: 상한만 낮춘다
    start = time.monotonic()
    r = run_shell(tmp_path, timeout_sec=6, command=f'{PY} -c "import sys, time; '
                  f'[sys.stdout.write(\'x\' * 100000) for _ in range(30)]; sys.stdout.flush(); time.sleep(30)"')
    assert time.monotonic() - start < 5.5  # 시간 초과(6초)를 기다리지 않고 상한에서 끊는다
    assert not r.ok and "출력 상한 초과로 종료" in r.text and "시간 초과:" not in r.text
    assert len(r.text) < 120_000  # 결과는 기존 100,000글자 자르기 규칙을 따른다

    r = run_shell(tmp_path, command=f'{PY} -c "print(\'hello\')"')
    assert r.ok and r.text == "종료 코드 0\nhello\n"  # 정상 명령의 결과는 이전과 같다


# ------------------------------------------------------------------ A4 비ASCII 쿠키·토큰·CSRF는 거부
def web_req(port, method, path, *, cookie=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Host": f"127.0.0.1:{port}"}
    if cookie is not None:
        headers["Cookie"] = f"{COOKIE}={cookie}"  # 비ASCII 값은 latin-1 바이트로 나간다(브라우저 밖 클라이언트처럼)
    if method == "POST":
        headers["Origin"] = f"http://127.0.0.1:{port}"
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=None if body is None else json.dumps(body).encode(), headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp, raw


def test_a4_non_ascii_cookie_token_csrf_are_refused_counted_and_blocked():
    clock = FakeClock()
    server = WebServer(WebAdapter(), port=0, clock=clock)
    server.start()
    try:
        port = server.port
        resp, _ = web_req(port, "GET", "/")  # 이 컴퓨터에서 열면 쿠키를 받는다(세션 하나 이상)
        good = resp.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]

        def state(cookie=good):
            return web_req(port, "GET", "/api/state", cookie=cookie)[0].status

        assert state() == 200
        assert state("\u00e9" * 10) == 401  # 1: 비ASCII 쿠키, 연결이 끊기지 않고 기존 거부 응답
        assert web_req(port, "GET", "/?token=%C3%A9")[0].status == 403  # 2: 비ASCII 토큰
        resp, raw = web_req(port, "POST", "/api/connect/telegram/token", cookie=good, body={"csrf": "\u00e9" * 5})
        assert resp.status == 403 and "확인 값" in raw.decode()  # 3: 비ASCII CSRF
        assert state() == 200  # 정상 쿠키 요청은 계속 200
        assert state("caf\u00e9") == 401 and state("\u00fc" * 3) == 401  # 4, 5
        assert state() == 429  # 실패 5번: 그 주소를 막는다
        clock.advance(61)
        assert state() == 200  # 차단이 풀리면 정상 요청은 다시 200
    finally:
        server.stop()


# ------------------------------------------------------------------ A5 웹 이벤트 번호가 재시작 뒤에도 이어진다
class FakeBrowser:
    """app.js의 번호 비교를 그대로 흉내 낸다: lastSeq를 올리고, 이미 가진 번호의 항목은 다시 그리지 않는다."""

    def __init__(self) -> None:
        self.last_seq = 0
        self.items: dict[int, dict] = {}

    def feed(self, events) -> None:
        for _seq, name, data in events:
            if name == "item":
                self.last_seq = max(self.last_seq, data["seq"])
                self.items.setdefault(data["seq"], data)

    def texts(self) -> list[str]:
        return [str(d.get("text")) for _, d in sorted(self.items.items())]


NEW_SERVER = """
import json, sys
from ohbuba.gateway.web.adapter import WebAdapter
a = WebAdapter()
a.add_user_message("재시작 뒤 새 메시지", "web-local")
_, backlog = a.subscribe(int(sys.argv[1]))  # 다시 연결한 브라우저: /events?after=<그 탭의 마지막 번호>
print(json.dumps(backlog, ensure_ascii=False))
"""


def test_a5_event_numbers_continue_after_server_restart(tmp_path):
    old = WebAdapter()
    browser = FakeBrowser()
    for i in range(5):
        old.add_user_message(f"이전 메시지 {i}", "web-local")
    browser.feed(old.subscribe(0)[1])
    assert len(browser.items) == 5
    script = tmp_path / "new_server.py"
    script.write_text(NEW_SERVER, encoding="utf-8")
    done = subprocess.run([sys.executable, str(script), str(browser.last_seq)], capture_output=True, timeout=60,
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    backlog = [tuple(e) for e in json.loads(done.stdout.decode("utf-8"))]
    browser.feed(backlog)
    assert "재시작 뒤 새 메시지" in browser.texts()  # 새로 고치지 않은 탭에도 새 항목이 보인다
    assert browser.texts()[:5] == [f"이전 메시지 {i}" for i in range(5)]  # 같은 서버가 돌던 동안의 항목은 그대로


# ------------------------------------------------------------------ A6 사용량 기록 실패가 요청을 죽이지 않는다
def test_a6_usage_record_failure_does_not_kill_the_request(tmp_path):
    secrets_mod.add_known(SECRET)
    try:
        rig = make_rig(tmp_path, [text_response("답입니다")])
        db = rig.observer._db
        real = db.execute

        def broken(sql, params=()):  # 호출 기록(calls)만 DB 쓰기 오류를 낸다
            if sql.lstrip().startswith("INSERT INTO calls"):
                raise sqlite3.OperationalError(f"disk I/O error {SECRET}")
            return real(sql, params)

        db.execute = broken
        log = io.StringIO()
        rig.observer.log = log
        rig.kernel.handle("안녕")
        assert rig.sink.responses and rig.sink.responses[-1].outcome == "answer"  # 요청이 끝까지 처리된다
        assert "답입니다" in rig.sink.responses[-1].text
        assert "사용량 기록 실패 1회" in log.getvalue() and SECRET not in log.getvalue()
    finally:
        secrets_mod.clear_known()


# ------------------------------------------------------------------ A7 웹 접속 토큰·세션 쿠키 값을 가림 목록에 등록
def test_a7_web_token_and_session_cookies_are_masked_and_list_follows_cookie_changes(tmp_path):
    from ohbuba.gateway.web import server as server_mod
    from ohbuba.logs import mask

    secrets_mod.clear_known()
    session_file = tmp_path / "web_sessions.json"
    server = WebServer(WebAdapter(), port=0, session_file=session_file)
    server.start()
    try:
        resp, _ = web_req(server.port, "GET", "/")  # 이 컴퓨터에서 열면 받는 쿠키
        cookie = resp.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]
        token = server.token
        line = f"접속 값 {token} 쿠키 {cookie}"
        assert token not in mask(line) and cookie not in mask(line)  # 로그
        r = run_shell(tmp_path, command=f'{PY} -c "print(\'{token}\'); print(\'{cookie}\')"')
        shown = secrets_mod.redact(r.text)  # 커널이 모델과 화면에 넘기기 전에 거치는 가림
        assert r.ok and token not in shown and cookie not in shown  # 도구 출력

        made = [cookie] + [server.new_session() for _ in range(server_mod.MAX_PERSISTED + 4)]
        live = set(server._sessions)
        gone = [v for v in made if v not in live]
        assert gone and all(v in secrets_mod._known for v in live)
        assert not any(v in secrets_mod._known for v in gone)  # 밀려난 쿠키는 목록에서 빠진다
    finally:
        server.stop()
    secrets_mod.clear_known()
    restarted = WebServer(WebAdapter(), port=0, session_file=session_file)  # 재시작: 해시로 이어지는 쿠키
    kept = next(v for v in reversed(made) if v in live)
    assert restarted.has_session(kept) and kept not in secrets_mod.redact(f"쿠키 {kept}")
    secrets_mod.clear_known()


# ------------------------------------------------------------------ A8 셸 자식 환경에 재시작용 환경변수를 넘기지 않는다
def test_a8_shell_child_env_drops_restart_variables(tmp_path, monkeypatch):
    monkeypatch.setenv("OHBUBA_DEV", "1")
    monkeypatch.setenv("OHBUBA_SERVICE", "1")
    monkeypatch.setenv("OHBUBA_LABEL", "keep-me")  # A2 4.1.4: 어부바 자신의 설정 변수(OHBUBA_*)도 넘기지 않는다
    monkeypatch.setenv("A8_PLAIN", "plain-value")
    code = "import os; print([os.environ.get(n) for n in ('OHBUBA_DEV', 'OHBUBA_SERVICE', 'OHBUBA_LABEL', 'A8_PLAIN')])"
    r = run_shell(tmp_path, command=f'{PY} -c "{code}"')
    assert r.ok and "[None, None, None, 'plain-value']" in r.text, r.text


# ------------------------------------------------------------------ A9 웹 구조의 상한
def test_a9_web_structures_stay_within_caps_and_current_session_survives(tmp_path):
    from ohbuba.gateway.web import adapter as adapter_mod
    from ohbuba.gateway.web import server as server_mod

    clock = FakeClock()
    adapter = WebAdapter()
    server = WebServer(adapter, port=0, clock=clock, session_file=tmp_path / "web_sessions.json")
    server.start()
    try:
        port = server.port
        resp, _ = web_req(port, "GET", "/")
        good = resp.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]
        server.csrf_for(good)
        for _ in range(server_mod.MAX_PERSISTED * 3):  # 쿠키 상한을 넘게 만든다. 그사이 정상 화면은 계속 쓴다
            server.csrf_for(server.new_session())
            assert web_req(port, "GET", "/api/state", cookie=good)[0].status == 200
        assert len(server._sessions) <= server_mod.MAX_PERSISTED
        assert set(server._csrf) <= set(server._sessions)  # 밀려난 쿠키의 CSRF도 함께 지워진다
        assert good in server._csrf and len(server._csrf) <= server_mod.MAX_CSRF

        for i in range(server_mod.MAX_FAILS + 50):  # 실패 주소 상한
            server.count_bad_input(f"10.9.{i // 250}.{i % 250}")
        assert len(server._fails) <= server_mod.MAX_FAILS
        for _ in range(server_mod.BLOCK_AFTER - 1):
            server.count_bad_input("10.8.0.1")
        clock.advance(server_mod.FAIL_TTL_SEC + 1)  # 오래된 실패 횟수는 만료된다
        server.count_bad_input("10.8.0.1")
        assert not server.blocked("10.8.0.1")
    finally:
        server.stop()

    adapter._emit("item", {"type": "card", "card_id": "c-old", "state": "pending", "title": "기다리는 카드"})
    for i in range(adapter_mod.MAX_ITEMS + 50):  # 화면 항목 상한
        adapter.add_user_message(f"메시지 {i}", "web-local")
    assert len(adapter._items) <= adapter_mod.MAX_ITEMS
    assert [c["card_id"] for c in adapter.pending_cards()] == ["c-old"]  # 기다리는 승인 카드는 남는다
    assert adapter.history(local=True)["items"][-1]["text"] == f"메시지 {adapter_mod.MAX_ITEMS + 49}"
