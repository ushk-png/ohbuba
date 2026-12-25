"""사용자 결정: 이름만 말해도 모델이 app.yaml 초안(app_draft_write)을 써서 외부 앱 설치를 시작한다. Telegram에서도 시작할 수 있다.

이번 사용자 메시지에 설치 요청이 있어야 하고, 초안은 이 턴 뒤 `/외부앱 설치 @모델 <초안>`으로 설치 카드에 오른다.
설치 카드와 도구 검토 카드는 그대로 이 컴퓨터에서 사용자가 승인한다. 해시는 PyPI 값만 쓴다.
실제 패키지는 설치하지 않는다(PyPI·pip는 가짜)."""

from __future__ import annotations

import venv
from pathlib import Path

from tools2e_helpers import Rig2C, call, text_response, tool_texts  # noqa: I001

from ohbuba.apps import commands as app_commands
from ohbuba.apps import installer
from ohbuba.apps.names import TOOL_PREFIX
from ohbuba.apps.review import MODEL_STARTED
from ohbuba.apps.store import AppStore
from ohbuba.config import ohbuba_home
from ohbuba.gateway.cards import ApprovalPolicy, Risk

ASK = "딥 리서치 프로그램 설치해줘"
FAKE_SERVER = Path(__file__).resolve().parents[1] / "fake_mcp_server.py"


def draft(version: str = "latest", extra: str = "") -> str:
    return f"""name: fake
description: 시험용 가짜 MCP 앱
package: fake-mcp
version: {version}
mcp:
  command: [python, "{FAKE_SERVER.as_posix()}"]
env: [PATH, LANG, SYSTEMROOT]
model: relay
model_env: {{base_url: OPENAI_BASE_URL, api_key: OPENAI_API_KEY}}
{extra}"""


def fake_pypi(monkeypatch) -> dict[str, list]:
    seen: dict[str, list] = {"installs": [], "facts": [], "latest": []}
    monkeypatch.setattr(installer, "latest_version", lambda p: seen["latest"].append(p) or "1.2.3")

    def facts(p, v):
        seen["facts"].append((p, v))
        return installer.Facts(p, v, "fake_mcp-1.2.3-py3-none-any.whl", "https://files.pythonhosted.org/f", "a" * 64, 1,
                               "2026-01-01", "MIT", ">=3.11", "https://github.com/example/fake", 0)

    monkeypatch.setattr(installer, "pypi_facts", facts)

    def fake_install(store, meta, f, **_extra):
        seen["installs"].append((meta.name, meta.version))
        venv.EnvBuilder(with_pip=False).create(store.venv_dir(meta.name))
        return {"lock": "fake-mcp==1.2.3\n", "installed_hash": installer.installed_hash(store.venv_dir(meta.name))}

    monkeypatch.setattr(installer, "install", fake_install)
    return seen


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


def write_call(content: str):
    return call("app_draft_write", {"content": content})


def test_name_only_request_drafts_resolves_latest_and_the_cards_still_decide(tmp_path, monkeypatch):
    seen = fake_pypi(monkeypatch)
    r = Rig2C(tmp_path, monkeypatch, [write_call(draft()), text_response("설치 카드를 띄울게요")], answers=True)
    cards = scripted_app_cards(r.approver, ("code",))
    try:
        r.say(ASK)
        assert "이 턴의 답이 나간 뒤 이 컴퓨터에 설치 카드가 뜹니다" in tool_texts(r)[0]
        assert seen["latest"] == ["fake-mcp"] and seen["facts"] == [("fake-mcp", "1.2.3")]  # 해시는 PyPI에서 읽은 값
        assert [c.tool for c in cards] == ["app_install", "app_tools_review"] and seen["installs"] == [("fake", "1.2.3")]
        review = cards[0].skill_review
        assert cards[0].warning == MODEL_STARTED and review["requested"] is False and cards[0].protected
        rows = dict(review["rows"])
        assert rows["패키지"].startswith("fake-mcp 1.2.3") and "latest" in rows["패키지"] and rows["파일 sha256(PyPI)"] == "a" * 64
        assert "relay" not in rows["MCP 실행 명령"] and "fake_mcp_server.py" in rows["MCP 실행 명령"] and "릴레이" in rows["모델"]
        assert "version: 1.2.3" in review["files"]["app.yaml"]  # 기록·카드에는 정한 버전만
        item = AppStore(ohbuba_home()).entry("fake")
        assert item["version"] == "1.2.3" and item["enabled"]
        assert any(t["model_name"] == f"{TOOL_PREFIX}fake_echo" for t in item["tools"])
    finally:
        r.kernel.apps().close_all()


def test_draft_install_needs_only_the_card_approval_without_a_check_box(tmp_path, monkeypatch):
    seen = fake_pypi(monkeypatch)
    r = Rig2C(tmp_path, monkeypatch, [write_call(draft("1.2.3")), text_response("끝")], answers=True)
    cards = scripted_app_cards(r.approver, ())
    r.say(ASK)
    assert [c.tool for c in cards] == ["app_install", "app_tools_review"] and seen["installs"] == [("fake", "1.2.3")]
    assert all("checks_required" not in c.skill_review for c in cards)


def test_draft_needs_an_install_request_and_rejects_bad_files(tmp_path, monkeypatch):
    seen = fake_pypi(monkeypatch)
    r = Rig2C(tmp_path / "a", monkeypatch, [write_call(draft()), text_response("끝")], answers=True)
    cards = scripted_app_cards(r.approver, ("code",))
    r.say("이 페이지 요약해줘")
    assert "설치 요청이 없음" in tool_texts(r)[0] and cards == [] and seen["installs"] == []
    r = Rig2C(tmp_path / "b", monkeypatch, [write_call(draft(extra="sha256: abc\n")), text_response("끝")], answers=True)
    cards = scripted_app_cards(r.approver, ("code",))
    r.say(ASK)
    assert "모르는 키: sha256" in tool_texts(r)[0] and cards == []  # 초안에 해시를 적지 못한다(PyPI 값만)


def test_telegram_can_start_but_cards_are_approved_only_on_this_computer(tmp_path, monkeypatch):
    seen = fake_pypi(monkeypatch)
    r = Rig2C(tmp_path, monkeypatch, [write_call(draft("1.2.3")), text_response("끝")], answers=True)
    cards = scripted_app_cards(r.approver, ("code",))
    r.kernel.turn_origin = ("telegram", "1")
    try:
        r.say(ASK)
        assert [c.tool for c in cards] == ["app_install", "app_tools_review"] and seen["installs"] == [("fake", "1.2.3")]
        assert all(c.risk == "local" for c in cards)
        policy = ApprovalPolicy(approve_high_risk_remote=True, approve_user_tools_remote=True)
        assert policy.decide(Risk.LOCAL, "low")[0] is False and policy.decide(Risk.LOCAL, "high")[0] is True
    finally:
        r.kernel.apps().close_all()
    assert app_commands.handle("검토 fake", r.kernel, remote=True, telegram=True) == app_commands.REMOTE_REFUSED
    assert app_commands.handle("삭제 fake 확인", r.kernel, remote=True, telegram=True) == app_commands.REMOTE_REFUSED


def test_lan_web_and_scheduled_runs_cannot_start(tmp_path, monkeypatch):
    seen = fake_pypi(monkeypatch)
    r = Rig2C(tmp_path / "a", monkeypatch, [write_call(draft("1.2.3")), text_response("끝")], answers=True)
    cards = scripted_app_cards(r.approver, ("code",))
    r.kernel.turn_origin = ("web", "web-remote")
    r.say(ASK)
    assert "이 채널에서는" in tool_texts(r)[0] and cards == [] and seen["installs"] == []
    assert app_commands.handle("설치 x.yaml", r.kernel, remote=True) == app_commands.REMOTE_REFUSED  # LAN 웹 직접 입력도
    r.kernel.apps().unattended = True
    r.kernel._rebuild_tools()
    assert "app_draft_write" not in [d["function"]["name"] for d in r.kernel._visible_defs()]


def test_user_typed_install_is_marked_as_the_user(tmp_path, monkeypatch):
    fake_pypi(monkeypatch)
    path = tmp_path / "app.yaml"
    path.write_text(draft("1.2.3"), encoding="utf-8")
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    cards = scripted_app_cards(r.approver, ("code",))
    try:
        app_commands.handle(f"설치 {path}", r.kernel, remote=False)
        assert cards[0].warning != MODEL_STARTED and dict(cards[0].skill_review["rows"])["시작한 쪽"] == "사용자(직접 입력)"
        assert app_commands.handle(f"설치 {path}", r.kernel, remote=False, by_model=True) == app_commands.MODEL_REFUSED
    finally:
        r.kernel.apps().close_all()
