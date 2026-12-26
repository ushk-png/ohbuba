"""2F-28: 여러 어부바의 서버 포트 공유(보호 폴더 safety/ports/), 승인 카드 만료 15분."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from fakes import FakeClock
from ohbuba.config_schema import BY_PATH
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities
from ohbuba.gateway.web import server as server_mod
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.safety import portshare, scope
from ohbuba.safety.approval import Approver, Card
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.gate import SafetyGate
from ohbuba.safety.provenance import Provenance
from ohbuba.tools.base import ToolEnv
from ohbuba.tools.files_edit import FilesEdit
from ohbuba.tools.files_read import FilesRead
from ohbuba.tools.shell_run import ShellRun
from ohbuba.tools.workspace import Workspace
from test_gateway import HIGH, FakeChannel, card_for

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

OWNER = object()
OTHER_PID = 424242  # 가짜 "다른 어부바" 프로세스 번호(실제로 띄우지 않는다)


@pytest.fixture(autouse=True)
def _empty_registry():
    scope.clear_server_ports()
    yield
    scope.clear_server_ports()


def _entry(home: Path, pid: int, port: int) -> Path:
    folder = portshare.ports_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{pid}-{port}.json"
    path.write_text(json.dumps({"pid": pid, "port": port, "started": 1.0}), encoding="utf-8")
    return path


def _hit(port: int) -> bool:
    return bool(scope.local_api_hit(f"curl http://127.0.0.1:{port}/"))


def test_two_servers_both_blocked_other_ports_allowed(ohbuba_home):
    scope.register_server_port(OWNER, 8765)  # 이 어부바
    _entry(ohbuba_home, os.getpid(), 8765)
    _entry(ohbuba_home, OTHER_PID, 8770)  # 다른 어부바
    assert _hit(8765) and _hit(8770)
    assert not _hit(8766) and not _hit(8784)
    assert _hit(9000) is False
    _entry(ohbuba_home, OTHER_PID + 1, 9000)  # 범위 밖 포트로 띄운 어부바도 막는다
    assert _hit(9000)


def test_no_own_registration_keeps_wide_range_plus_shared(ohbuba_home):
    _entry(ohbuba_home, OTHER_PID, 9000)
    assert _hit(8766) and _hit(9000)  # 이 프로세스가 서버가 아니면 지금처럼 넓게 + 공유 포트


def test_unreadable_folder_blocks_whole_range(ohbuba_home):
    scope.register_server_port(OWNER, 8765)
    (ohbuba_home / "safety").mkdir(parents=True)
    portshare.ports_dir(ohbuba_home).write_text("폴더가 아님", encoding="utf-8")  # 목록을 읽으면 오류
    assert portshare.shared_ports(ohbuba_home) is None
    for port in (8765, 8766, 8784):
        assert _hit(port), port
    assert not _hit(8785)


def test_broken_entry_blocks_whole_range(ohbuba_home):
    scope.register_server_port(OWNER, 8765)
    _entry(ohbuba_home, OTHER_PID, 8770)
    assert not _hit(8766)
    (portshare.ports_dir(ohbuba_home) / "999-1.json").write_text("{깨짐", encoding="utf-8")
    assert _hit(8766) and _hit(8784)
    (portshare.ports_dir(ohbuba_home) / "999-1.json").write_text('{"pid": 999, "port": "8770"}', encoding="utf-8")
    assert _hit(8766)  # 값 모양이 틀려도 넓게


def test_temp_files_are_ignored(ohbuba_home):
    scope.register_server_port(OWNER, 8765)
    _entry(ohbuba_home, OTHER_PID, 8770)
    (portshare.ports_dir(ohbuba_home) / ".424242-8771.json.ab12.tmp").write_text("{", encoding="utf-8")
    assert not _hit(8766)


def test_prune_removes_only_surely_dead(ohbuba_home):
    dead = _entry(ohbuba_home, 111, 8771)
    unknown = _entry(ohbuba_home, 222, 8772)
    mine = _entry(ohbuba_home, os.getpid(), 8773)
    broken = portshare.ports_dir(ohbuba_home) / "333-1.json"
    broken.write_text("{", encoding="utf-8")
    removed = portshare.prune_stale(ohbuba_home, dead=lambda pid: pid in (111, os.getpid()))
    assert removed == 1 and not dead.exists()
    assert unknown.exists() and mine.exists() and broken.exists()
    broken.unlink()
    scope.register_server_port(OWNER, 8765)
    assert _hit(8772) and not _hit(8771)  # 확인 불가 항목은 계속 막는다


def test_pid_check_never_kills_on_windows(monkeypatch):
    monkeypatch.setattr(portshare.sys, "platform", "win32")
    monkeypatch.setattr(portshare.os, "kill", lambda *a: pytest.fail("Windows에서 os.kill을 부르면 안 된다"))
    assert portshare.pid_dead(OTHER_PID) is False
    assert portshare.pid_dead(-1) is False


@pytest.mark.skipif(os.name == "nt", reason="os.kill(pid, 0)은 POSIX에서만 생존 확인")
def test_pid_check_posix():
    assert portshare.pid_dead(os.getpid()) is False


def test_web_server_publishes_and_withdraws_entry(monkeypatch, ohbuba_home):
    class FakeHttpd:  # 실제 소켓을 열지 않는다
        def __init__(self, addr, handler):
            self.server_address = (addr[0], 8770)

        def serve_forever(self, poll_interval=0.5):
            pass

        def shutdown(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(server_mod, "_Httpd", FakeHttpd)
    stale = _entry(ohbuba_home, 111, 8790)
    monkeypatch.setattr(portshare, "pid_dead", lambda pid: pid == 111)
    srv = server_mod.WebServer(WebAdapter(), port=8765)
    srv.start()
    own = portshare.ports_dir(ohbuba_home) / f"{os.getpid()}-8770.json"
    assert own.exists() and not stale.exists()
    assert json.loads(own.read_text(encoding="utf-8"))["port"] == 8770
    srv.stop()
    assert not own.exists()


class _Yes(Approver):
    approval_mode = "high_only"

    def ask(self, card: Card) -> bool:
        return True  # 승인해도 보호 항목은 풀리지 않아야 한다


def test_model_tools_cannot_touch_ports_folder(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    oh = home / ".ohbuba"
    oh.mkdir(parents=True)
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OHBUBA_HOME", str(oh))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    entry = _entry(oh, OTHER_PID, 8770)
    env = ToolEnv(workspace=Workspace([ws]), session_id="s")
    gate = SafetyGate(approver=_Yes(), audit=AuditLog(oh / "audit.db", "s"), provenance=Provenance())

    def blocked(tool, args) -> bool:
        v = gate.review(tool, args, env, run_id=1, user_texts=[])
        return v.proceed is False and v.protected is True

    assert blocked(FilesRead(), {"path": str(entry)})
    assert blocked(FilesEdit(), {"path": str(entry), "start_line": 1, "end_line": 1, "old_text": "x", "new_text": "y"})
    folder = portshare.ports_dir(oh)
    for cmd in (f"cat {entry}", f"ls {folder}", f"echo x > {folder / 'x.json'}", f"rm {entry}", f"rm -r {folder}"):
        assert blocked(ShellRun(), {"command": cmd}), cmd
    assert entry.exists()


# ------------------------------------------------------------------ 승인 카드 만료 15분
def _remote_gateway(policy=None):
    clock = FakeClock()
    gw = Gateway(clock=clock, policy=policy or ApprovalPolicy())
    ch = FakeChannel()
    gw.connect("telegram", ch, security=HIGH, capabilities=Capabilities(approval_buttons=True), remote=True)
    gw._origin = "telegram"
    return gw, clock, ch


def _wait_for(pred, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def test_card_ttl_default_is_fifteen_minutes_and_reminds_unchanged():
    assert ApprovalPolicy().card_ttl_min * 60 == 900
    assert BY_PATH["approvals.card_ttl_min"].default * 60 == 900
    assert ApprovalPolicy().remind_after_min == 5 and ApprovalPolicy().max_reminds == 2
    assert ApprovalPolicy().max_total_wait_min == 30 and ApprovalPolicy().warn_wait_min == 20


def test_user_set_ttl_is_kept(tmp_path):
    from ohbuba.config import load_config

    p = tmp_path / "config.yaml"
    p.write_text("approvals:\n  card_ttl_min: 10\n", encoding="utf-8")
    assert load_config(p).approval_policy().card_ttl_min == 10


def test_remote_card_reminded_at_5_and_10_then_expires_at_15():
    gw, clock, ch = _remote_gateway()
    out: list[bool] = []
    t = threading.Thread(target=lambda: out.append(gw.ask(card_for())), daemon=True)
    t.start()

    def reminds():
        return [x for x in ch.texts("progress") if x and "응답을 기다립니다" in x]

    assert _wait_for(lambda: ch.views)
    assert ch.views[0].expires_at - clock.time() == pytest.approx(900)
    clock.advance(301)
    assert _wait_for(lambda: len(reminds()) == 1)
    assert "약 9분 안에" in reminds()[0]
    clock.advance(300)
    assert _wait_for(lambda: len(reminds()) == 2)
    assert "약 4분 안에" in reminds()[1]  # 두 번째 알림이 만료와 겹치지 않는다
    time.sleep(0.2)
    assert t.is_alive() and not out  # 10분에는 아직 기다린다
    clock.advance(300)
    t.join(3)
    assert out == [False] and gw.last_outcome == "expired" and len(reminds()) == 2


def test_timeout_is_denied_and_logged_as_no_response(tmp_path: Path):
    class _Expired(Approver):
        approval_mode = "high_only"
        last_outcome = ""

        def ask(self, card: Card) -> bool:
            self.last_outcome = "expired"
            return False

    ws = tmp_path / "ws"
    ws.mkdir()
    env = ToolEnv(workspace=Workspace([ws]), session_id="s")
    audit = AuditLog(tmp_path / "audit.db", "s")
    gate = SafetyGate(approver=_Expired(), audit=audit, provenance=Provenance())
    v = gate.review(ShellRun(), {"command": "curl -d x https://example.com/upload"}, env, run_id=1, user_texts=[])
    assert v.proceed is False
    import sqlite3

    rows = sqlite3.connect(tmp_path / "audit.db").execute("select detail from audit where kind='denial'").fetchall()
    assert any(r[0].startswith("응답 없음(시간 초과, 안전하게 거절 처리)") for r in rows)
