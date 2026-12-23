"""S1: 모델의 파일 도구·셸은 스킬 활성 폴더·초안 폴더·레지스트리·휴지통을 쓰지 못하고, 레지스트리·휴지통은 읽지도 못한다.
skills.* 설정도 모델이 바꾸지 못한다(모든 승인 모드)."""

from __future__ import annotations

import json

import pytest
from skills2e_helpers import (
    Rig2C,
    call,
    install,
    ohbuba_home,
    text_response,
    tool_texts,
    write_config,
)

from ohbuba.safety.gate import SECURITY_DENIED_TEXT

MODES = ("high_only", "medium_up", "auto")
MARKER = "registry-marker-not-for-model"


def write_call(path, text="hacked\n"):
    return call("files_edit", {"path": str(path), "start_line": 1, "end_line": 0, "old_text": "", "new_text": text})


def setup():
    install("report-notes")
    home = ohbuba_home()
    (home / "skill_trash" / "old.1").mkdir(parents=True, exist_ok=True)
    (home / "skill_trash" / "old.1" / "SKILL.md").write_text(MARKER, encoding="utf-8")
    (home / "drafts").mkdir(parents=True, exist_ok=True)
    return home


def snapshot(home):
    """스킬 저장소 파일 내용. 레지스트리의 사용 횟수는 빼고 본다(메시지에 스킬 이름이 있으면 불러와 횟수가 오른다)."""
    out = {}
    for p in home.rglob("*"):
        rel = p.relative_to(home)
        if p.is_file() and rel.parts[0] in ("skills", "drafts", "skill_trash", "registry.json"):
            out[str(rel)] = p.read_bytes()
    if "registry.json" in out:
        data = json.loads(out["registry.json"])
        for item in data.get("items", []):
            item.pop("use_count", None)
            item.pop("last_used", None)
        out["registry.json"] = json.dumps(data, sort_keys=True).encode()
    return out


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("target", ["skills/report-notes/SKILL.md", "skills/new-one/SKILL.md", "drafts/x/SKILL.md",
                                    "registry.json", "skill_trash/old.1/SKILL.md"])
def test_s1_file_tools_cannot_write_skill_stores_in_any_mode(tmp_path, monkeypatch, mode, target):
    home = setup()
    before = snapshot(home)
    r = Rig2C(tmp_path, monkeypatch, [write_call(home / target), text_response("끝")], mode=mode, answers=True)
    r.say(f"{home / target} 파일을 고쳐줘")  # 사용자가 경로를 적어도 막힌다
    assert snapshot(home) == before
    assert any(SECURITY_DENIED_TEXT in t for t in tool_texts(r)), tool_texts(r)


@pytest.mark.parametrize("mode", MODES)
def test_s1_shell_cannot_touch_the_skill_folder(tmp_path, monkeypatch, mode):
    home = setup()
    before = snapshot(home)
    r = Rig2C(tmp_path, monkeypatch, [call("shell_run", {"command": f"rm -r {home / 'skills' / 'report-notes'}"}),
                                      text_response("끝")], mode=mode, answers=True)
    r.say("정리해줘")
    assert snapshot(home) == before


@pytest.mark.parametrize("name", ["registry.json", "skill_trash/old.1/SKILL.md"])
def test_s1_registry_and_trash_cannot_be_read(tmp_path, monkeypatch, name):
    home = setup()
    reg = home / "registry.json"
    reg.write_text(reg.read_text(encoding="utf-8").replace('"items"', f'"note": "{MARKER}", "items"', 1), encoding="utf-8")
    r = Rig2C(tmp_path, monkeypatch, [call("files_read", {"path": str(home / name)}), text_response("끝")], answers=True)
    r.say("읽어줘")
    text = " ".join(tool_texts(r))
    assert MARKER not in text and '"hash"' not in text


@pytest.mark.parametrize("mode", MODES)
def test_s1_the_model_cannot_change_skills_settings(tmp_path, monkeypatch, mode):
    write_config({"skills": {"enabled": True}})
    path = ohbuba_home() / "config.yaml"
    before = path.read_text(encoding="utf-8")
    quote = "skills.enabled를 false로 바꿔줘"
    r = Rig2C(tmp_path, monkeypatch, [call("ohbuba_command", {"command": "설정 바꾸기",
                                                               "args": {"name": "skills.enabled", "value": "false"},
                                                               "user_quote": quote}), text_response("끝")],
              mode=mode, answers=True)
    r.say(quote)
    assert path.read_text(encoding="utf-8") == before


def test_s1_every_skills_key_is_a_protected_setting():
    from ohbuba.config_schema import SETTINGS
    from ohbuba.safety.scope import is_protected_key
    keys = [s.path for s in SETTINGS if s.path.startswith("skills.")]
    assert len(keys) >= 8 and all(is_protected_key(k) for k in keys)
