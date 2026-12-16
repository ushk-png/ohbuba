from __future__ import annotations

import pytest

from ohbuba.config import DEFAULTS, ConfigError, load_config, ohbuba_home


def test_missing_file_gives_defaults(tmp_path):
    cfg = load_config(tmp_path / "none.yaml")
    assert cfg.raw == DEFAULTS
    assert cfg.model_name == "grok-4.7" and cfg.provider == "xai"
    assert cfg.run_time_limit_min == 15 and cfg.slow_call_sec == 60


def test_override_merges_deeply_and_keeps_other_defaults(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("model:\n  name: grok-x\nrun_time_limit_min: 5\n", encoding="utf-8")
    cfg = load_config(path)
    assert cfg.model_name == "grok-x" and cfg.provider == "xai"
    assert cfg.run_time_limit_min == 5
    assert cfg.raw["context"]["working_set_max_tokens"] == 120_000


def test_defaults_are_not_mutated_by_loading(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("model:\n  name: other\n", encoding="utf-8")
    load_config(path)
    assert DEFAULTS["model"]["name"] == "grok-4.7"


def test_empty_file_is_defaults(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("", encoding="utf-8")
    assert load_config(path).raw == DEFAULTS


@pytest.mark.parametrize("text", ["- a\n- b\n", "run_time_limit_min: 0\n", "slow_call_sec: abc\n",
                                  "run_time_limit_min: true\n", "a: [unclosed\n"])
def test_bad_config_gives_what_why_next(tmp_path, text):
    path = tmp_path / "c.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError) as info:
        load_config(path)
    msg = info.value.format()
    assert msg.startswith("오류: ") and "이유:" in msg and "다음:" in msg


def test_home_env_var(tmp_path, monkeypatch):
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "h"))
    assert ohbuba_home() == tmp_path / "h"
    monkeypatch.delenv("OHBUBA_HOME")
    assert ohbuba_home().name == ".ohbuba"
