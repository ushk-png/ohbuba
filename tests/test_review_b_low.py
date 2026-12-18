"""점검 B 낮음 항목 수정 시험. 항목 번호는 점검 보고서의 번호(S=데이터, C=비용, D=문서)."""

from __future__ import annotations

import errno
import re
import sqlite3
from pathlib import Path

import pytest

from fakes import make_rig
from ohbuba.models.fake import text_response

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- 문서와 오류 문구
def test_d5_doctor_reports_login_state():
    from ohbuba import auth
    from ohbuba.setup_commands import FAIL, OK, WARN, _login_check

    missing = _login_check()
    assert missing.level == WARN and "ohbuba login" in missing.hint
    auth.save_token(auth.Token(access="a" * 20, refresh="r" * 20, expires=auth.now_ms() - 1000))
    assert _login_check().level == OK  # 만료돼도 갱신 토큰이 있으면 실행 때 새로 받는다
    auth.save_token(auth.Token(access="a" * 20, refresh=None, expires=auth.now_ms() - 1000))
    stale = _login_check()
    assert stale.level == WARN and "ohbuba login" in stale.hint
    assert stale.level != FAIL and "a" * 20 not in stale.message  # 토큰 값은 보이지 않는다


def test_d6_docs_match_code():
    from ohbuba.config_schema import CONFIG_VERSION

    for doc in (ROOT / "docs").glob("*.md"):
        if doc.name.startswith("OhBuba-"):
            continue  # 지시서는 쓸 때의 기록이라 그대로 둔다
        text = doc.read_text(encoding="utf-8")
        for found in re.findall(r"`config_version`은 (\d+)", text):
            assert int(found) == CONFIG_VERSION, doc.name
        assert "화면에 두지 않습니다" not in text, doc.name
    assert "점검 6개" not in (ROOT / "docs" / "mac-quickstart.md").read_text(encoding="utf-8")


def test_d6_wrong_provider_message_has_no_internal_stage_name():
    from ohbuba.cli import default_model_factory
    from ohbuba.config import Config
    from ohbuba.errors import ConfigError

    config = Config()
    config.raw["model"]["provider"] = "other"
    with pytest.raises(ConfigError) as info:
        default_model_factory(config)
    assert "1단계" not in info.value.why


def test_d7_telegram_help_explains_each_command():
    from ohbuba.gateway.telegram.adapter import COMMANDS, HELP_TEXT

    for name in COMMANDS:
        line = next(line for line in HELP_TEXT.splitlines() if line.startswith(f"/{name}"))
        assert len(line) > len(name) + 4  # 이름 뒤에 설명이 있다


def test_d8_cli_help_uses_plain_words():
    from ohbuba.cli import build_parser

    text = build_parser().format_help()
    assert "고정 앞부분" not in text and "실패 사례 검사" not in text
    run = build_parser().parse_args(["run", "x"])
    assert run.command == "run"
    sub_help = next(a for a in build_parser()._actions if a.dest == "command").choices["run"].format_help()
    assert "작업 폴더" in sub_help and "읽기 범위" not in sub_help


def test_d9_quickstart_explains_the_one_time_address():
    text = (ROOT / "docs" / "mac-quickstart.md").read_text(encoding="utf-8")
    assert "토큰 필요 없음" not in text and "한 번 쓰는 열쇠" in text


def test_s12_disk_full_is_named_in_plain_words():
    from ohbuba.errors import is_disk_full

    assert is_disk_full(OSError(errno.ENOSPC, "No space left on device"))
    assert is_disk_full(sqlite3.OperationalError("database or disk is full"))
    assert not is_disk_full(sqlite3.OperationalError("database is locked"))
    assert not is_disk_full(ValueError("x"))


def test_s12_kernel_says_disk_is_full(tmp_path):
    def full(_request):
        raise sqlite3.OperationalError("database or disk is full")

    rig = make_rig(tmp_path, [full, text_response("x")])
    rig.kernel.handle("안녕")
    assert "디스크 공간이 부족" in rig.sink.responses[-1].text
