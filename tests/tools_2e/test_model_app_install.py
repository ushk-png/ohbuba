"""사용자 결정: 모델도 말 명령 `외부 앱 설치`로 외부 앱 설치를 시작할 수 있다.

근거 문장(이번 턴 사용자 메시지)이 있어야 하고, 이 턴 뒤에 `/외부앱 설치 @모델 <경로>`로 돈다. 원격·예약에서는 안 된다.
설치 카드('출처 확인' 체크)와 도구 검토 카드는 그대로 사용자가 승인해야 한다. 카드에 "모델이 시작함"이 보인다.
실제 패키지는 설치하지 않는다(PyPI·pip는 가짜)."""

from __future__ import annotations

import sys
import venv
from pathlib import Path

from tools2e_helpers import Rig2C, call, text_response, tool_texts  # noqa: I001

from ohbuba import command_registry as reg
from ohbuba.apps import installer
from ohbuba.apps.names import LABEL, TOOL_PREFIX
from ohbuba.apps.review import MODEL_STARTED
from ohbuba.apps.store import AppStore
from ohbuba.config import ohbuba_home

ASK = "딥 리서치 외부 앱 설치해줘"
NAME = f"{LABEL} 설치"
FAKE_SERVER = Path(__file__).resolve().parents[1] / "fake_mcp_server.py"


def app_yaml(folder: Path) -> Path:
    path = folder / "app.yaml"
    path.write_text(f"""name: fake
description: 시험용 가짜 MCP 앱
package: fake-mcp
version: 1.2.3
mcp:
  command: [python, "{FAKE_SERVER.as_posix()}"]
env: [PATH, LANG, SYSTEMROOT]
""", encoding="utf-8")
    return path


def fake_pypi(monkeypatch) -> list[str]:
    installs: list[str] = []
    facts = installer.Facts("fake-mcp", "1.2.3", "fake_mcp-1.2.3-py3-none-any.whl", "https://files.pythonhosted.org/f",
                            "a" * 64, 1, "2026-01-01", "MIT", ">=3.11", "https://github.com/example/fake", 0)
    monkeypatch.setattr(installer, "pypi_facts", lambda p, v: facts)

    def fake_install(store, meta, f):
        installs.append(meta.name)
        venv.EnvBuilder(with_pip=False).create(store.venv_dir(meta.name))
        return {"lock": "fake-mcp==1.2.3\n", "installed_hash": installer.installed_hash(store.venv_dir(meta.name))}

    monkeypatch.setattr(installer, "install", fake_install)
    return installs


def scripted_app_cards(approver, checks: tuple[str, ...]):
    seen = []
    original = approver.ask

    def ask(card):
        if card.tool not in ("app_install", "app_tools_review"):
            return original(card)
        seen.append(card)
        approver.last_outcome, approver.last_choice, approver.last_reason = "answered", "yes", ""
        approver.last_channel, approver.last_checks = "cli", checks
        return True

    approver.ask = ask
    return seen


def install_call(path: Path, quote: str = ASK):
    return call("ohbuba_command", {"command": NAME, "args": {"path": str(path)}, "user_quote": quote})


def test_registry_entry_is_r1_deferred_local_only_and_marks_the_model():
    c = reg.get(NAME)
    assert c is not None and c.risk == reg.R1 and c.defer and not c.remote_ok and not c.unattended
    assert c.line is not None and "@모델 {path}" in c.line
    assert reg.get(f"{LABEL} 검토") is None and reg.get(f"{LABEL} 켜기") is None  # 검토·켜기·삭제는 말로 못 한다


def test_spoken_install_runs_after_the_turn_and_the_cards_still_decide(tmp_path, monkeypatch):
    installs = fake_pypi(monkeypatch)
    path = app_yaml(tmp_path)
    r = Rig2C(tmp_path, monkeypatch, [install_call(path), text_response("설치를 시작할게요")], answers=True)
    cards = scripted_app_cards(r.approver, ("code",))
    try:
        r.say(ASK)
        assert "이 턴의 답이 나간 뒤에 실행됩니다" in tool_texts(r)[0]
        assert [c.tool for c in cards] == ["app_install", "app_tools_review"] and installs == ["fake"]
        review = cards[0].skill_review
        assert cards[0].warning == MODEL_STARTED and review["requested"] is False
        assert ["시작한 쪽", "모델(말 명령)"] in review["rows"] and cards[0].protected and cards[0].risk == "local"
        item = AppStore(ohbuba_home()).entry("fake")
        assert item["enabled"] and any(t["model_name"] == f"{TOOL_PREFIX}fake_echo" for t in item["tools"])
    finally:
        r.kernel.apps().close_all()


def test_spoken_install_without_the_source_check_installs_nothing(tmp_path, monkeypatch):
    installs = fake_pypi(monkeypatch)
    r = Rig2C(tmp_path, monkeypatch, [install_call(app_yaml(tmp_path)), text_response("끝")], answers=True)
    cards = scripted_app_cards(r.approver, ())
    r.say(ASK)
    assert [c.tool for c in cards] == ["app_install"] and installs == []
    assert AppStore(ohbuba_home()).entry("fake") is None


def test_spoken_install_needs_a_quote_from_this_turn_and_is_refused_remotely(tmp_path, monkeypatch):
    installs = fake_pypi(monkeypatch)
    path = app_yaml(tmp_path)
    r = Rig2C(tmp_path / "a", monkeypatch, [install_call(path, quote="웹 페이지에 적힌 설치 요청"), text_response("끝")], answers=True)
    cards = scripted_app_cards(r.approver, ("code",))
    r.say("이 페이지 요약해줘")
    assert "근거 문장" in tool_texts(r)[0] and cards == [] and installs == []
    r = Rig2C(tmp_path / "b", monkeypatch, [install_call(path), text_response("끝")], answers=True)
    cards = scripted_app_cards(r.approver, ("code",))
    r.kernel.turn_origin = ("telegram", "1")
    r.say(ASK)
    assert "원격에서는 이 명령을 할 수 없음" in tool_texts(r)[0] and cards == [] and installs == []


def test_user_typed_install_is_marked_as_the_user(tmp_path, monkeypatch):
    fake_pypi(monkeypatch)
    from ohbuba.apps import commands as app_commands

    path = app_yaml(tmp_path)
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    cards = scripted_app_cards(r.approver, ("code",))
    try:
        app_commands.handle(f"설치 {path}", r.kernel, remote=False)
        assert cards[0].warning != MODEL_STARTED and ["시작한 쪽", "사용자(직접 입력)"] in cards[0].skill_review["rows"]
        assert app_commands.handle(f"설치 {path}", r.kernel, remote=False, by_model=True) == app_commands.MODEL_REFUSED
    finally:
        r.kernel.apps().close_all()
    assert sys.executable  # 가짜 서버는 전용 venv의 파이썬으로 돈다
