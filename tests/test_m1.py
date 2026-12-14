"""M1 맥 설치와 개발 실행: 자동 재시작 감시, 재시작 약속, LaunchAgent 서비스, 로그 가리기, 끊긴 작업 알림, 포트 안내."""

from __future__ import annotations

import io
import json
import os
import plistlib
import re
import stat
import sys
import time
from pathlib import Path

import pytest

from ohbuba import interrupt, restart
from ohbuba.devrun import Supervisor, changed, snapshot
from ohbuba.logs import LogStream, mask
from ohbuba.portinfo import explain_busy, who_uses
from ohbuba.restart import RestartResult
from ohbuba.service import KEYCHAIN_NOTE, Service

# ------------------------------------------------------------------ 자동 재시작 감시


class FakeProc:
    def __init__(self, ignore_term=False):
        self.code = None
        self.terminated = self.killed = False
        self.ignore_term = ignore_term

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True
        if not self.ignore_term:
            self.code = 0

    def kill(self):
        self.killed = True
        self.code = -9

    def wait(self, timeout=None):
        return self.code


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, sec):
        self.t += sec


def make_supervisor(snaps, spawned, request=None, **kw):
    """snaps: 호출 순서대로 돌려줄 스냅샷 목록(다 쓰면 마지막 값 반복)."""
    clock = Clock()
    seq = list(snaps)

    def take():
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def spawn():
        p = FakeProc(**kw)
        spawned.append(p)
        return p

    out = io.StringIO()
    return Supervisor(spawn, take, out, request_path=request, sleep=clock.sleep, now=clock.now, debounce=1.0,
                      interval=0.5), out, clock


def run_for(sup, clock, seconds):
    sup.run(until=lambda: clock.t >= seconds)


A = {"a.py": (1, 1)}


def test_a_change_restarts_once_after_the_quiet_second():
    spawned = []
    sup, out, clock = make_supervisor([A, A, {"a.py": (2, 1)}, {"a.py": (2, 1)}], spawned)
    run_for(sup, clock, 5)
    assert len(spawned) == 2 and spawned[0].terminated and sup.restarts == 1
    assert "변경됨: a.py" in out.getvalue()


def test_burst_of_changes_is_one_restart():
    spawned = []
    snaps = [A] + [{"a.py": (i, 1)} for i in range(2, 8)] + [{"a.py": (8, 1)}]
    sup, out, clock = make_supervisor(snaps, spawned)
    run_for(sup, clock, 8)
    assert sup.restarts == 1 and len(spawned) == 2  # 0.5초 간격으로 계속 바뀌면 멈춘 뒤 1초 지나 한 번만


def test_no_change_no_restart_and_crash_waits_for_the_next_change():
    spawned = []
    sup, out, clock = make_supervisor([A], spawned)
    run_for(sup, clock, 5)
    assert sup.restarts == 0 and len(spawned) == 1
    spawned2 = []
    sup2, out2, clock2 = make_supervisor([A, A, A, {"a.py": (2, 1)}], spawned2)
    sup2.proc = None
    orig = sup2._spawn

    def crashing():
        p = orig()
        p.code = 1  # 시작하자마자 죽음
        return p

    sup2._spawn = crashing
    run_for(sup2, clock2, 6)
    assert out2.getvalue().count("프로세스가 끝났습니다") == 2 and sup2.restarts == 1  # 조용히 반복 시작하지 않는다


def test_request_file_restarts_immediately_and_is_consumed(tmp_path):
    req = tmp_path / "restart.request"
    spawned = []
    sup, out, clock = make_supervisor([A], spawned, request=req)
    req.write_text("1")
    run_for(sup, clock, 2)
    assert sup.restarts == 1 and not req.exists() and "화면의 다시 시작 요청" in out.getvalue()


def test_child_that_ignores_sigterm_is_killed():
    spawned = []
    sup, out, clock = make_supervisor([A, {"a.py": (2, 1)}], spawned, ignore_term=True)
    run_for(sup, clock, 20)
    assert spawned[0].killed and "강제로" in out.getvalue()


def test_snapshot_watches_source_static_and_config_but_not_caches(tmp_path):
    (tmp_path / "pkg" / "static").mkdir(parents=True)
    (tmp_path / "pkg" / "__pycache__").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("x")
    (tmp_path / "pkg" / "static" / "app.js").write_text("x")
    (tmp_path / "pkg" / "__pycache__" / "a.cpython.pyc").write_text("x")
    cfg = tmp_path / "config.yaml"
    cfg.write_text("a: 1")
    s1 = snapshot([tmp_path / "pkg"], [cfg])
    assert sorted(Path(k).name for k in s1) == ["a.py", "app.js", "config.yaml"]
    cfg.write_text("a: 22")
    assert [Path(k).name for k in changed(s1, snapshot([tmp_path / "pkg"], [cfg]))] == ["config.yaml"]
    (tmp_path / "pkg" / "b.py").write_text("y")
    assert any(k.endswith("b.py") for k in changed(s1, snapshot([tmp_path / "pkg"], [cfg])))  # 새 파일도 변경


# ------------------------------------------------------------------ 재시작 약속


def test_restart_modes(monkeypatch, ohbuba_home):
    for var in (restart.ENV_DEV, restart.ENV_SERVICE):
        monkeypatch.delenv(var, raising=False)
    assert restart.restart_mode() == "none"
    result = restart.request_restart()
    assert isinstance(result, RestartResult) and not result.ok and "ohbuba dev" in result.message
    monkeypatch.setenv(restart.ENV_DEV, "1")
    assert restart.restart_mode() == "dev"
    result = restart.request_restart()
    assert result.ok and restart.request_file().exists() and restart.request_file().parent == ohbuba_home


def test_service_restart_calls_launchctl_kickstart(monkeypatch):
    calls = []
    monkeypatch.delenv(restart.ENV_DEV, raising=False)
    monkeypatch.setenv(restart.ENV_SERVICE, "1")
    monkeypatch.setenv(restart.ENV_LABEL, "com.ohbuba.test")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)  # Windows에는 getuid가 없다
    monkeypatch.setattr("ohbuba.restart.subprocess.Popen", lambda cmd, **kw: calls.append(cmd))
    result = restart.request_restart()
    assert result.ok and result.mode == "service"
    assert calls[0][:3] == ["launchctl", "kickstart", "-k"] and calls[0][3].endswith("/com.ohbuba.test")


# ------------------------------------------------------------------ 서비스(LaunchAgent)


class FakeLaunchctl:
    """launchctl 대역: bootstrap/bootout/kickstart/print만 흉내 낸다."""

    def __init__(self):
        self.loaded = False
        self.calls = []

    def __call__(self, cmd):
        self.calls.append(cmd[1:])
        action = cmd[1]
        if action == "bootstrap":
            if self.loaded:
                return 5, "already loaded"
            self.loaded = True
            return 0, ""
        if action == "bootout":
            if not self.loaded:
                return 3, "not found"
            self.loaded = False
            return 0, ""
        if action == "kickstart":
            return (0, "") if self.loaded else (113, "not found")
        if action == "print":
            return (0, "\tstate = running\n\tpid = 4242\n") if self.loaded else (113, "not found")
        return 1, "?"


@pytest.fixture
def svc(tmp_path, ohbuba_home):
    out = io.StringIO()
    runner = FakeLaunchctl()
    service = Service(out, runner=runner, agents_dir=tmp_path / "LaunchAgents", label="com.ohbuba.test", uid=501,
                      python="/venv/bin/python", sleep=lambda s: None)
    return service, out, runner


def text(out):
    return out.getvalue()


def test_install_writes_user_level_plist_with_autostart_off(svc, tmp_path):
    service, out, runner = svc
    ws = tmp_path / "proj"
    ws.mkdir()
    assert service.install(ws, 9000, False, False) == 0
    data = plistlib.loads(service.plist.read_bytes())
    assert data["RunAtLoad"] is False and data["KeepAlive"] is False  # 자동 시작 기본 꺼짐
    assert data["ProgramArguments"][:5] == ["/venv/bin/python", "-m", "ohbuba", "web", "--workspace"]
    assert "--port" in data["ProgramArguments"] and "--log-file" in data["ProgramArguments"]
    assert data["EnvironmentVariables"]["OHBUBA_SERVICE"] == "1"
    assert service.plist.parent == tmp_path / "LaunchAgents" and not runner.calls  # 설치는 시작하지 않는다
    assert KEYCHAIN_NOTE in text(out) and "꺼짐" in text(out)


def test_install_refuses_home_and_is_idempotent(svc, tmp_path):
    service, out, runner = svc
    assert service.install(Path.home(), None, False, False) == 2 and not service.installed()
    ws = tmp_path / "proj"
    ws.mkdir()
    assert service.install(ws, None, False, True) == 0
    assert plistlib.loads(service.plist.read_bytes())["RunAtLoad"] is True
    assert service.install(ws, None, False, True) == 0 and "이미 같은 설정" in text(out)


def test_lifecycle_install_start_restart_status_stop_uninstall(svc, tmp_path, ohbuba_home):
    service, out, runner = svc
    assert service.start() == 2  # 설치 전
    ws = tmp_path / "proj"
    ws.mkdir()
    service.install(ws, None, False, False)
    assert service.start() == 0 and runner.loaded and "pid 4242" in text(out)
    assert service.start() == 0 and "이미 실행 중" in text(out)
    runner.calls.clear()
    assert service.restart() == 0 and ["kickstart", "-k", "gui/501/com.ohbuba.test"] in runner.calls
    (ohbuba_home / "web-login.url").write_text("http://127.0.0.1:8765/?token=abc")
    service.status()
    assert "상태: running (pid 4242)" in text(out) and "?token=abc" in text(out)
    assert service.install(ws, 1234, False, False) == 2  # 실행 중에는 설정을 바꿀 수 없다
    assert service.stop() == 0 and not runner.loaded
    assert service.restart() == 0 and runner.loaded  # 멈춘 뒤의 restart는 start와 같다
    logs = ohbuba_home / "logs"
    logs.mkdir(exist_ok=True)
    (logs / "ohbuba.log").write_text("x")
    (logs / "ohbuba.log.1").write_text("x")
    (ohbuba_home / "web-sessions.json").write_text("[]")
    (ohbuba_home / "config.yaml").write_text("keep: 1")
    assert service.uninstall() == 0
    assert not service.plist.exists() and not runner.loaded
    assert not logs.exists() and not (ohbuba_home / "web-login.url").exists() and not (ohbuba_home / "web-sessions.json").exists()
    assert (ohbuba_home / "config.yaml").read_text() == "keep: 1"  # 사용자의 설정은 남긴다


def test_status_when_not_installed_and_logs(svc, ohbuba_home):
    service, out, runner = svc
    service.status()
    assert "설치되어 있지 않습니다" in text(out)
    service.logs(5, False)
    assert "아직 로그가 없습니다" in text(out)
    log = ohbuba_home / "logs" / "ohbuba.log"
    log.parent.mkdir(parents=True)
    log.write_text("\n".join(f"line{i}" for i in range(10)) + "\n")
    out.truncate(0)
    out.seek(0)
    service.logs(3, False)
    assert text(out).splitlines()[-3:] == ["line7", "line8", "line9"]


def test_service_is_macos_only(monkeypatch):
    from ohbuba.cli import main

    monkeypatch.setattr(sys, "platform", "linux")
    out = io.StringIO()
    assert main(["service", "status"], stdout=out) == 2 and "macOS" in out.getvalue()


# ------------------------------------------------------------------ 로그(가리기, 돌려 쓰기, 권한)


FAKE_KEY = "xai-" + "A1b2C3d4" * 5  # 키 모양의 가짜 값(실제 키 아님)


def test_log_masks_secrets_tokens_and_home(ohbuba_home):
    line = f"주소 http://127.0.0.1:8765/?token=AbCdEf_123-xyz 키 {FAKE_KEY} 경로 {Path.home()}/proj"
    masked = mask(line)
    assert "AbCdEf_123-xyz" not in masked and FAKE_KEY not in masked and str(Path.home()) not in masked
    assert "?token=" in masked and "~/proj" in masked
    assert "abc123" not in mask("http://127.0.0.1:1/?token=abc123")  # 짧은 토큰도 가린다


def test_log_stream_writes_masked_lines_with_private_mode(tmp_path):
    path = tmp_path / "logs" / "ohbuba.log"
    stream = LogStream(path)
    stream.write(f"시작 token=SECRETTOKEN123 {FAKE_KEY}\n둘째 줄\n끝나지 않은")
    stream.flush()
    stream.close()
    content = path.read_text(encoding="utf-8")
    assert "SECRETTOKEN123" not in content and FAKE_KEY not in content
    assert "둘째 줄" in content and "끝나지 않은" in content
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_log_rotates_with_a_size_cap(tmp_path):
    path = tmp_path / "ohbuba.log"
    stream = LogStream(path, max_bytes=2000, backups=3)
    for i in range(200):
        stream.write(f"줄 번호 {i} " + "가" * 30 + "\n")
    stream.close()
    files = sorted(p.name for p in tmp_path.glob("ohbuba.log*"))
    assert files == ["ohbuba.log", "ohbuba.log.1", "ohbuba.log.2", "ohbuba.log.3"]
    assert all(p.stat().st_size <= 2600 for p in tmp_path.glob("ohbuba.log*"))  # 상한 근처(한 줄 여유)


# ------------------------------------------------------------------ 끊긴 작업 알림


def test_interrupt_marker_roundtrip_and_privacy(ohbuba_home):
    assert interrupt.consume() is None
    interrupt.record("web", False, 0, 0)  # 끊긴 것이 없으면 표시를 만들지 않는다
    assert not interrupt.marker_path().exists()
    interrupt.record("telegram", True, 2, 1)
    raw = interrupt.marker_path().read_text()
    assert set(json.loads(raw)) == {"channel", "running", "waiting", "cards", "ts"}  # 대화 내용은 남기지 않는다
    text, channel = interrupt.consume()
    assert channel == "telegram" and "진행 중이던 작업 1개" in text and "대기 중이던 작업 2개" in text and "승인 카드 1개" in text
    assert interrupt.consume() is None  # 한 번만 알린다


# ------------------------------------------------------------------ 포트 안내


def test_port_explanation_names_the_program_without_killing_it(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")  # Windows에서는 조회를 건너뛰는 것이 정상이라 플랫폼을 고정한다
    calls = []

    def runner(cmd):
        calls.append(cmd)
        return "p4321\ncpython3.13\n"

    assert who_uses(8765, runner) == "python3.13(pid 4321)"
    message = explain_busy(8765, 8766, runner)
    assert "python3.13(pid 4321)" in message and "8766" in message and "종료하지 않습니다" in message
    assert all(c[0] == "lsof" for c in calls)  # 조회만 한다
    assert who_uses(8765, lambda cmd: "") is None
    assert "다른 프로그램이" in explain_busy(8765, 8766, lambda cmd: "")


# ------------------------------------------------------------------ 웹 서버: 재시작해도 이어지는 로그인, 접속 주소 파일


def test_sessions_survive_restart_via_hashes_only(tmp_path):
    from ohbuba.gateway.hub import Gateway
    from ohbuba.gateway.web.adapter import WEB_CAPABILITIES, WEB_SECURITY, WebAdapter
    from ohbuba.gateway.web.server import WebServer

    sess, login = tmp_path / "web-sessions.json", tmp_path / "web-login.url"
    login.write_text("http://x/?token=t")

    def server():
        gw = Gateway()
        ad = WebAdapter(gw.policy)
        gw.connect("web", ad, security=WEB_SECURITY, capabilities=WEB_CAPABILITIES)
        return WebServer(ad, port=0, session_file=sess, login_file=login)

    first = server()
    cookie = first.try_token("127.0.0.1", first.token)
    assert cookie and not login.exists()  # 접속 주소는 한 번 쓰면 지워진다
    assert cookie not in sess.read_text()  # 원본 쿠키 값은 저장하지 않는다
    if sys.platform != "win32":
        assert stat.S_IMODE(sess.stat().st_mode) == 0o600
    second = server()  # 재시작
    assert second.has_session(cookie) and not second.has_session("other")
    assert second.token != first.token


def test_plain_server_does_not_persist_sessions(tmp_path):
    from ohbuba.gateway.hub import Gateway
    from ohbuba.gateway.web.adapter import WebAdapter
    from ohbuba.gateway.web.server import WebServer

    gw = Gateway()
    s = WebServer(WebAdapter(gw.policy), port=0)
    cookie = s.try_token("127.0.0.1", s.token)
    s2 = WebServer(WebAdapter(gw.policy), port=0)
    assert not s2.has_session(cookie)


# ------------------------------------------------------------------ run_web: SIGTERM 정리 경로, 끊긴 작업 표시, 포트 안내


def test_run_web_records_interrupted_task_and_announces_it_next_time(tmp_path, ohbuba_home, monkeypatch):
    import argparse
    import threading

    from ohbuba.gateway.web.run import run_web
    from test_integration import Stack, wait_for  # 같은 조립 도우미

    def die(request):
        raise KeyboardInterrupt  # SIGTERM 처리기가 일으키는 것과 같다

    s = Stack(tmp_path, ohbuba_home, [die])
    monkeypatch.setattr("ohbuba.gateway.web.run.attach_telegram", lambda *a, **k: None)
    ns = argparse.Namespace(lan=False, port=0, config=None, config_sub=None)
    t = threading.Thread(target=lambda: run_web(ns, s.config, s.gateway, s.kernel, s.observer, s.audit, s.session,
                                                s.out, s.err, until=s.stop), daemon=True)
    t.start()
    url = wait_for(lambda: re.search(r"http://127\.0\.0\.1:(\d+)/\?token=(\S+)", s.out.getvalue()), "주소")
    s.port = int(url.group(1))
    resp, _ = s.req("GET", f"/?token={url.group(2)}")
    s.cookie = resp.getheader("Set-Cookie").split(";")[0]
    s.web_say("오래 걸리는 작업")
    t.join(10)
    assert not t.is_alive()  # 끊기면 깨끗이 끝난다
    data = json.loads(interrupt.marker_path().read_text())
    assert data["running"] is True and data["channel"] == "web"
    s.fake.close()

    # 다음 시작: 같은 홈에서 새로 켜면 알림이 사용자에게 남는다
    s2 = Stack(tmp_path, ohbuba_home, [])
    s2.start(monkeypatch)
    wait_for(lambda: any("중단되었습니다" in i.get("text", "") for i in s2.history()), "중단 알림")
    assert not interrupt.marker_path().exists()
    s2.close()


def test_dev_command_passes_web_options_and_top_level_options(monkeypatch, tmp_path):
    from ohbuba.cli import main

    seen = {}
    monkeypatch.setattr("ohbuba.cli.run_dev", lambda rest, top, out, cfg: seen.update(rest=rest, top=top) or 0)
    assert main(["--workspace", str(tmp_path), "--profile", "general", "dev", "--port", "9100", "--lan"]) == 0
    assert seen["rest"] == ["--port", "9100", "--lan"]
    assert seen["top"] == ["--workspace", str(tmp_path), "--profile", "general"]


def test_run_without_message_means_web_and_with_message_stays_one_shot(monkeypatch):
    from ohbuba.cli import build_parser

    args = build_parser().parse_args(["run"])
    assert args.message is None and args.port is None and args.lan is False
    assert build_parser().parse_args(["run", "안녕"]).message == "안녕"


def test_port_lookup_is_skipped_on_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert who_uses(8765, lambda cmd: "p1\ncx\n") is None
    assert "다른 프로그램이" in explain_busy(8765, 8766, lambda cmd: "p1\ncx\n")


def test_lan_address_lookup_does_not_hang_on_slow_hostname(monkeypatch):
    import threading

    from ohbuba.gateway.web import server

    release = threading.Event()
    monkeypatch.setattr(server.socket, "gethostbyname_ex", lambda name: (release.wait(5), (name, [], ["10.1.2.3"]))[1])
    start = time.monotonic()
    assert server._hostname_addresses(limit=0.2) == []
    assert time.monotonic() - start < 2
    release.set()
