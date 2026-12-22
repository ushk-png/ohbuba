"""2F-21: ohbuba_command에는 도구 전체 규칙이 없고, 사용자가 적은 폴더 안의 스킬 가져오기는 한 번 더 묻지 않는다."""

from __future__ import annotations

from types import SimpleNamespace

from ohbuba.safety.rules import NO_RULE_TOOLS, RuleStore
from ohbuba.tools.ohbuba_command import _under_named_folder


def _env(tmp_path, texts):
    return SimpleNamespace(workspace=SimpleNamespace(original_root=tmp_path), user_texts=texts)


def test_ohbuba_command_never_gets_a_tool_wide_rule(tmp_path):
    assert "ohbuba_command" in NO_RULE_TOOLS
    store = RuleStore.__new__(RuleStore)
    assert store.key_for("ohbuba_command", {}, None) is None
    assert store.key_for("web_fetch", {}, None) == ("tool", "web_fetch")


def test_skill_path_under_a_folder_the_user_wrote_is_trusted(tmp_path):
    pack = tmp_path / "pack"
    (pack / "a-skill").mkdir(parents=True)
    env = _env(tmp_path / "ws", [f"스킬은 다음 폴더에 있어: {pack}", "모두 설치해줘"])
    assert _under_named_folder(str(pack / "a-skill"), env)
    assert not _under_named_folder(str(tmp_path / "other" / "x"), env)
    assert not _under_named_folder("/etc/passwd", env)
    assert not _under_named_folder(str(pack), env)  # 폴더 자체가 아니라 그 아래만


def test_trailing_colon_and_windows_style_names_are_handled(tmp_path):
    pack = tmp_path / "pack"
    (pack / "s").mkdir(parents=True)
    env = _env(tmp_path / "ws", [f"폴더는 {pack}: 여기야"])
    assert _under_named_folder(str(pack / "s"), env)
