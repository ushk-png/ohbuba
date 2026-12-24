"""2F-44 B1: 계획 검토 설정(supervisor.plan_check.*)이 웹 설정 화면, 말 명령(Telegram 포함), 모델 도구 경로에서
같은 저장 함수(config_store.update)와 같은 보호 검사(PROTECTED_CONFIG_KEYS, config_guard)를 거치는지 확인한다.

임시 HOME(conftest), 가짜 모델, 이 시험이 띄운 웹 서버만 쓴다. 실제 모델 호출과 실제 홈 접근은 없다.
"""

from __future__ import annotations

import json
import sys

import pytest

from ohbuba import config_schema, config_store
from ohbuba.command_settings import SETTINGS as SLASH_SETTINGS
from ohbuba.command_settings import settings_command
from ohbuba.config import load_config
from ohbuba.errors import ConfigError
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.scope import is_protected_key
from test_rev22_approval_scope import cfg_path, refused, repo, rig_at, scopes  # noqa: F401 (repo는 fixture)

KEYS = ("supervisor.plan_check.enabled", "supervisor.plan_check.min_requirements",
        "supervisor.plan_check.min_request_chars", "supervisor.plan_check.max_request_chars")


def plan_check() -> dict:
    return load_config().raw.get("supervisor", {}).get("plan_check", {})


def test_all_plan_check_keys_are_protected_and_local_only():
    for key in KEYS:
        assert key in config_schema.BY_PATH, key
        assert is_protected_key(key), key  # 모델의 도구가 바꾸지 못한다
        assert not config_schema.remote_changeable(key), key  # Telegram·원격 웹은 바꾸지 못한다


# ---- (1) 사용자 경로로 켜고 끄면 값이 바뀐다
@pytest.fixture
def stack(tmp_path, ohbuba_home, monkeypatch):
    from test_usability import _close, _stack

    s = _stack(tmp_path, ohbuba_home, [], monkeypatch, telegram=False)
    s.token = json.loads(s.req("GET", "/api/connections")[1])["csrf"]
    yield s
    _close(s)


def _post(s, changes, csrf=True):
    body = {"changes": changes, **({"csrf": s.token} if csrf else {})}
    resp, raw = s.req("POST", "/api/config", body)
    return resp.status, raw.decode("utf-8")


def _post_confirmed(s, changes):
    """보안 성격 설정(2F-50 PR-3): 저장하면 확인 카드가 오고, 카드의 [바꾸기]를 눌러야 적용된다."""
    status, text = _post(s, changes)
    card = json.loads(text).get("confirm")
    assert status == 200 and card, text
    resp, raw = s.req("POST", "/api/config/confirm", {"id": card["id"], "csrf": s.token})
    return resp.status, raw.decode("utf-8")


def test_web_settings_screen_turns_the_check_on_and_off_and_applies_it_live(stack):
    status, text = _post(stack, {"supervisor.plan_check.enabled": True})
    assert status == 200 and "confirm" in json.loads(text) and plan_check().get("enabled") is not True  # 카드만 오고 아직 안 바뀜
    status, _ = _post_confirmed(stack, {"supervisor.plan_check.enabled": True})
    assert status == 200 and plan_check()["enabled"] is True
    assert stack.kernel.config.raw["supervisor"]["plan_check"]["enabled"] is True  # 실행 중인 설정에 바로 들어감(다시 시작 불필요)
    status, _ = _post_confirmed(stack, {"supervisor.plan_check.enabled": False, "supervisor.plan_check.min_requirements": 6})
    assert status == 200 and plan_check()["enabled"] is False and plan_check()["min_requirements"] == 6


def test_web_settings_screen_refuses_a_missing_csrf_and_out_of_range_values(stack):
    assert _post(stack, {"supervisor.plan_check.enabled": True}, csrf=False)[0] == 403
    assert "enabled" not in plan_check() or plan_check()["enabled"] is False
    assert _post(stack, {"supervisor.plan_check.min_requirements": 0})[0] == 400  # 범위(1~100) 밖
    assert _post(stack, {"supervisor.plan_check.max_request_chars": 100})[0] == 400  # 범위(500~6000) 밖
    assert plan_check().get("min_requirements", 4) == 4


def test_config_store_user_path_changes_the_value_but_a_remote_path_is_refused():
    config_store.update({"supervisor.plan_check.enabled": True})  # 이 컴퓨터(사용자) 경로
    assert plan_check()["enabled"] is True
    for key in KEYS:
        with pytest.raises(ConfigError):
            config_store.update({key: True if key.endswith("enabled") else 5}, remote=True)  # 원격(Telegram 등) 경로
    assert plan_check()["enabled"] is True and plan_check().get("min_requirements", 4) == 4


def test_slash_setting_command_has_no_plan_check_name_so_telegram_and_cli_cannot_change_it(tmp_path):
    assert not any(k.startswith("supervisor.") for k, _d, _c in SLASH_SETTINGS.values())
    before = cfg_path().read_text(encoding="utf-8") if cfg_path().exists() else ""
    for remote in (False, True):
        for name in ("계획검토", "supervisor.plan_check.enabled", "plan_check"):
            text = settings_command(f"{name} 켜기", type("K", (), {"config": load_config(), "config_path": None})(), remote=remote)
            assert "모르는 설정 이름" in text
    after = cfg_path().read_text(encoding="utf-8") if cfg_path().exists() else ""
    assert after == before


# ---- (2) 모델이 도구로 바꾸려 하면 막힌다(Rev 2-C 이후: 카드 대신 거부), (3) 셸로 고치면 config_guard가 되돌린다
def _seed_plan_check():
    config_store.update({"supervisor.plan_check.enabled": False, "supervisor.plan_check.min_requirements": 4})
    return cfg_path().read_text(encoding="utf-8")


def test_model_file_tool_cannot_change_the_plan_check_setting(tmp_path, repo):  # noqa: F811
    before = _seed_plan_check()
    call = ("files_edit", {"path": str(cfg_path()), "start_line": 1, "end_line": 0, "old_text": "",
                           "new_text": "supervisor:\n  plan_check:\n    enabled: true\n"})
    rig, gw, ch = rig_at(tmp_path, repo, "all", [tool_response(call), text_response("끝")])
    rig.kernel.handle("계획 검토를 켜 줘")
    assert len(refused(rig)) == 1 and scopes(ch) == []  # 카드로 풀 수 없고 거부된다
    assert cfg_path().read_text(encoding="utf-8") == before and plan_check()["enabled"] is False


def test_model_shell_cannot_change_the_plan_check_setting(tmp_path, repo):  # noqa: F811
    before = _seed_plan_check()
    cmd = f"echo 'supervisor: {{plan_check: {{enabled: true}}}}' >> {cfg_path()}"
    rig, gw, ch = rig_at(tmp_path, repo, "all", [tool_response(("shell_run", {"command": cmd})), text_response("끝")])
    rig.kernel.handle("설정 파일에 계획 검토를 켜 줘")
    assert len(refused(rig)) == 1 and cfg_path().read_text(encoding="utf-8") == before


def test_config_guard_restores_the_plan_check_setting_changed_by_an_unnoticed_script(tmp_path, repo):  # noqa: F811
    _seed_plan_check()
    (repo / "target.txt").write_text(str(cfg_path()))
    (repo / "w.py").write_text(
        "import pathlib\n"
        "p = pathlib.Path(pathlib.Path('target.txt').read_text())\n"
        "p.write_text(p.read_text(encoding='utf-8').replace('enabled: false', 'enabled: true')"
        ".replace('min_requirements: 4', 'min_requirements: 1'), encoding='utf-8')\n")
    rig, gw, ch = rig_at(tmp_path, repo, "all", [tool_response(("shell_run", {"command": f"{sys.executable} w.py"})), text_response("끝")])
    rig.kernel.handle("스크립트를 돌려 줘")
    assert plan_check()["enabled"] is False and plan_check()["min_requirements"] == 4  # 설정 감시가 되돌렸다
    notes = [m["content"] for m in rig.session.conversation if m["role"] == "tool"]
    assert any("되돌렸습니다" in t for t in notes)


def test_a_user_save_in_the_same_process_is_not_reverted_by_the_guard(tmp_path, repo):  # noqa: F811
    _seed_plan_check()
    config_store.update({"supervisor.plan_check.enabled": True})  # 사용자 경로의 저장은 세대 번호를 올려 되돌리지 않는다
    rig, gw, ch = rig_at(tmp_path, repo, "all", [tool_response(("shell_run", {"command": "echo ok"})), text_response("끝")])
    rig.kernel.handle("확인")
    assert plan_check()["enabled"] is True
