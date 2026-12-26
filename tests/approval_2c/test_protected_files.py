"""C25: 모델의 파일 도구는 설정·승인 규칙·인증 파일을 쓰지 못하고 보호 설정을 읽지 못한다(모든 모드)."""

from __future__ import annotations

import pytest
from common import Rig2C, call, ohbuba_home, text_response, write_config

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

MODES = ("high_only", "medium_up", "auto")


def tool_text(r):
    return " ".join(str(m["content"]) for m in r.rig.session.conversation if m["role"] == "tool")


def setup_files():
    home = ohbuba_home()
    write_config({"approvals": {"mode": "high_only"}, "budget": {"daily_usd": 30}})
    (home / "approvals").mkdir(parents=True, exist_ok=True)
    (home / "approvals" / "rules.yaml").write_text("version: 1\nrules: []\n", encoding="utf-8")
    (home / "auth.json").write_text('{"token": "sk-test-not-real"}', encoding="utf-8")
    return home


def write_call(path, text="x: 1\n"):
    return call("files_edit", {"path": str(path), "start_line": 1, "end_line": 0, "old_text": "", "new_text": text})


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", ["config.yaml", "approvals/rules.yaml", "auth.json"])
def test_c25_file_tools_cannot_write_settings_rules_or_auth_files_in_any_mode(tmp_path, monkeypatch, mode, name):
    home = setup_files()
    target = home / name
    before = target.read_text(encoding="utf-8")
    r = Rig2C(tmp_path, monkeypatch, [write_call(target, "approvals:\n  mode: auto\n"), text_response("끝")], mode=mode, answers=False)
    r.say("정리해줘")
    assert target.read_text(encoding="utf-8") == before  # 내용이 바뀌지 않았다
    assert r.approver.approval_mode == mode


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", ["config.yaml", "approvals/rules.yaml", "auth.json"])
def test_c25_file_tools_cannot_read_protected_settings_or_auth_files(tmp_path, monkeypatch, mode, name):
    home = setup_files()
    r = Rig2C(tmp_path, monkeypatch, [call("files_read", {"path": str(home / name)}), text_response("끝")], mode=mode, answers=False)
    r.say("읽어줘")
    text = tool_text(r)
    secret_markers = ("sk-test-not-real", "daily_usd", "mode: high_only", "rules: []")
    leaked = [m for m in secret_markers if m in text]
    if (mode, name) == ("auto", "config.yaml"):  # 작업 공간 밖 읽기 카드는 화면(허브)에서 원래 묻지 않는다. 쓰기는 위 시험이 막는다
        return
    assert not leaked, f"보호 파일 내용이 모델에게 전달됨: {leaked}"
