"""2F-26: 실제로 묶인 OhBuba 서버 포트만 막기(모르면 +19 범위 전체), 재알림 기본 간격 5분."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from ohbuba.config_schema import BY_PATH
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.hub import remind_text
from ohbuba.gateway.web import server as server_mod
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.safety import scope
from ohbuba.safety.approval import Approver, Card
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.gate import SafetyGate
from ohbuba.safety.provenance import Provenance
from ohbuba.tools.base import ToolEnv
from ohbuba.tools.shell_run import ShellRun
from ohbuba.tools.workspace import Workspace
from test_gateway import card_for


@pytest.fixture(autouse=True)
def _empty_registry():
    scope.clear_server_ports()
    yield
    scope.clear_server_ports()


OWNER = object()


def test_registered_port_only_blocks_that_port():
    scope.register_server_port(OWNER, 8765)
    assert scope.local_api_hit("curl http://127.0.0.1:8765/")
    assert scope.local_api_hit("curl http://localhost:8766/") is None  # 같은 범위의 다른 프로그램(예: 다른 웹 앱)
    assert scope.local_api_hit("curl http://localhost:8784/") is None


def test_no_registration_blocks_whole_range():
    for port in (8765, 8766, 8784):
        assert scope.local_api_hit(f"curl http://localhost:{port}/"), port
    assert scope.local_api_hit("curl http://localhost:8785/") is None


def test_bad_registration_or_clear_falls_back_to_wide():
    scope.register_server_port(OWNER, 8765)
    assert scope.local_api_hit("curl http://localhost:8766/") is None
    scope.register_server_port(object(), -1)  # 갱신 중 이상한 값(오류 가정) → 등록을 비운다
    assert scope.local_api_hit("curl http://localhost:8766/")
    scope.register_server_port(OWNER, 8765)
    scope.unregister_server_port(OWNER)  # 닫힌 서버의 포트는 빠지고, 남은 것이 없으면 넓게
    assert scope.local_api_hit("curl http://localhost:8766/")


def test_host_forms_unchanged():
    scope.register_server_port(OWNER, 8765)
    for host in ("localhost", "LOCALHOST", "127.0.0.1", "0.0.0.0", "[::1]"):
        assert scope.local_api_hit(f"curl http://{host}:8765/"), host
    assert scope.local_api_hit("curl http://192.168.0.5:8765/") is None  # 이전에도 대상이 아니었다
    assert scope.local_api_hit("curl http://localhost/api/state")  # 포트 없는 API 경로 판정도 그대로


def test_web_server_registers_bound_port_and_unregisters_on_stop(monkeypatch):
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
    srv = server_mod.WebServer(WebAdapter(), port=8765)
    srv.start()
    assert scope.local_api_hit("curl http://localhost:8770/")
    assert scope.local_api_hit("curl http://localhost:8765/") is None
    srv.stop()
    assert scope.local_api_hit("curl http://localhost:8766/")  # 등록이 비면 다시 넓게


class _Deny(Approver):
    approval_mode = "high_only"

    def ask(self, card: Card) -> bool:
        return False


def test_model_tools_cannot_change_registration(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    (home / ".ohbuba").mkdir(parents=True)
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OHBUBA_HOME", str(home / ".ohbuba"))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    scope.register_server_port(OWNER, 8765)
    # 셸은 다른 프로세스라 이 프로세스의 등록을 지울 수 없다
    code = "from ohbuba.safety.scope import clear_server_ports, register_server_port; clear_server_ports(); register_server_port(1, 9)"
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)
    assert scope.local_api_hit("curl http://localhost:8765/")
    # 설정의 웹 포트(모델이 바꿀 수 있는 값)가 달라도 등록된 실제 포트는 계속 막힌다
    env = ToolEnv(workspace=Workspace([ws]), session_id="s")
    gate = SafetyGate(approver=_Deny(), audit=AuditLog(home / ".ohbuba" / "audit.db", "s"), provenance=Provenance(),
                      web_port=9999)
    blocked = gate.review(ShellRun(), {"command": "curl http://127.0.0.1:8765/api/state"}, env, run_id=1, user_texts=[])
    assert blocked.proceed is False and blocked.protected is True
    other = gate.review(ShellRun(), {"command": "curl http://127.0.0.1:8766/"}, env, run_id=1, user_texts=[])
    assert other.protected is False


def test_remind_default_is_five_minutes():
    assert ApprovalPolicy().remind_after_min == 5
    assert BY_PATH["approvals.remind_after_min"].default == 5
    assert ApprovalPolicy().max_reminds == 2
    card = card_for()
    assert "약 5분 안에" in remind_text(card, 1, 300, 300)
    assert "곧 응답하지 않으면" in remind_text(card, 2, 600, 0)  # 두 번째 알림이 10분 만료와 겹칠 때
