"""`/설정 실행시간한도`는 실제 실행 시간 한도(run_time_limit_min)를 바꾼다. 범위는 1~limits.hard_max_minutes."""

from __future__ import annotations

from fakes import make_rig
from ohbuba.command_settings import settings_command
from ohbuba.config import load_config
from ohbuba.models.fake import text_response, tool_response


def _kernel(tmp_path, steps=(), **kwargs):
    return make_rig(tmp_path, list(steps), **kwargs).kernel


def test_the_slash_command_sets_the_limit_that_the_run_is_checked_against(tmp_path):
    k = _kernel(tmp_path)
    out = settings_command("실행시간한도 10", k)
    assert "30에서 10으로" in out and "바로 적용" in out and "/설정 실행시간한도 30" in out
    assert k._limits.base("time") == 10 * 60  # limitctl이 읽는 한도
    saved = load_config().raw
    assert saved["run_time_limit_min"] == 10 and saved["limits"]["hard_max_minutes"] == 90  # 연장 상한은 그대로


def test_values_outside_one_to_the_hard_maximum_are_refused(tmp_path):
    k = _kernel(tmp_path)
    for bad in ("0", "91", "-5", "1.5", "열"):
        assert "올바르지 않습니다" in settings_command(f"실행시간한도 {bad}", k), bad
    assert k.config.run_time_limit_min == 30
    assert "바꿨습니다" in settings_command("실행시간한도 90", k)
    assert "바꿨습니다" in settings_command("실행시간한도 1", k)


def test_the_guidance_shows_the_current_maximum_and_no_old_25(tmp_path):
    k = _kernel(tmp_path)
    for text in (settings_command("", k), settings_command("실행시간한도", k), settings_command("실행시간한도 0", k),
                 settings_command("없는이름 1", k)):
        assert "1~90(분)" in text and "25" not in text and "{max}" not in text
    k.config.raw["limits"]["hard_max_minutes"] = 40
    assert "1~40(분)" in settings_command("실행시간한도 41", k)


def _tool_call(value, quote):
    return tool_response(("ohbuba_command", {"command": "설정 바꾸기", "args": {"name": "실행시간한도", "value": value},
                                             "user_quote": quote}))


def test_the_model_cannot_set_a_value_that_the_user_did_not_say(tmp_path):
    k = _kernel(tmp_path, [_tool_call("80", "작업을 오래 해 줘"), text_response("끝")])
    k.handle("작업을 오래 해 줘")
    assert k.config.run_time_limit_min == 30 and load_config().raw["run_time_limit_min"] == 30


def test_the_model_cannot_write_the_key_into_the_config_file(tmp_path, ohbuba_home):
    path = ohbuba_home / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("run_time_limit_min: 30\n", encoding="utf-8")
    edit = tool_response(("files_edit", {"path": str(path), "start_line": 1, "end_line": 1,
                                         "old_text": "run_time_limit_min: 30\n", "new_text": "run_time_limit_min: 90\n"}))
    k = _kernel(tmp_path, [edit, text_response("끝")])
    k.handle("정리해 줘")
    assert load_config().raw["run_time_limit_min"] == 30
