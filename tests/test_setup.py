"""C4 설정 마법사와 명령: 비밀 저장, 설정 고쳐 쓰기, connect/channels/disconnect/doctor, 채널 명령 등록부.

실제 Telegram, 실제 OS 보안 저장소에 접속하지 않는다(가짜 Bot API 서버와 가짜 키체인).
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import types
from pathlib import Path

import pytest
import yaml

from fake_telegram import FakeBotApi
from fakes import FakeClock
from ohbuba import config_schema, config_store
from ohbuba.channel_commands import (
    NOTHING_TO_STOP,
    STOP_TEXT,
    attach_telegram,
    register_channel_commands,
)
from ohbuba.cli import main
from ohbuba.config import load_config
from ohbuba.errors import ConfigError
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.telegram import BotApi
from ohbuba.gateway.telegram.adapter import PAIRED_TEXT
from ohbuba.safety import secrets
from ohbuba.safety.secrets import redact
from ohbuba.secret_store import FILE, KEYCHAIN, TELEGRAM_TOKEN, KeyringBackend, SecretStore, mask
from ohbuba.setup_commands import (
    CHECKS,
    FAIL,
    OK,
    SetupContext,
    print_qr,
    run_doctor,
    run_local_command,
)

TOKEN = "123456789:" + "FakeTokenForTestsOnly" + "x" * 14  # 봇 토큰 모양의 가짜 값(실제 토큰 아님)
USER = 4242
POSIX = os.name != "nt"


class FakeKeyring:
    """keyring 모듈 대역(get_password, set_password, delete_password)."""

    def __init__(self, fail_set: bool = False) -> None:
        self.values: dict[tuple[str, str], str] = {}
        self.fail_set = fail_set

    def get_password(self, service, name):
        return self.values.get((service, name))

    def set_password(self, service, name, value):
        if self.fail_set:
            raise RuntimeError("저장소 잠김")
        self.values[(service, name)] = value

    def delete_password(self, service, name):
        if (service, name) not in self.values:
            raise KeyError(name)
        del self.values[(service, name)]


@pytest.fixture
def server():
    fake = FakeBotApi(token=TOKEN)
    yield fake
    fake.close()


@pytest.fixture
def keyring():
    return FakeKeyring()


def make_ctx(server, ohbuba_home, keyring=None, *, answers="", secret=TOKEN, push_code=True, clock=None):
    clock = clock or FakeClock()
    out = io.StringIO()
    asked: list[str] = []

    def getpass(prompt: str) -> str:
        asked.append(prompt)
        return secret

    def qr(link: str, stream) -> bool:
        if push_code:  # 폰에서 링크를 연 것처럼 '/start 코드'를 보낸다
            server.push_message(USER, "/start " + link.split("start=", 1)[1], date=clock.time())
        return True

    store = SecretStore(KeyringBackend(keyring) if keyring is not None else None, ohbuba_home / "secrets")
    ctx = SetupContext(out=out, inp=io.StringIO(answers), getpass=getpass, store=store,
                       api_factory=lambda value: BotApi(value, base_url=server.base_url, clock=clock,
                                                        sleep=clock.advance),
                       clock=clock, sleep=lambda s: clock.advance(60), poll_timeout=0, qr=qr)
    ctx.asked = asked
    return ctx


def args(**kw):
    base = {"channel": "telegram", "new_token": False, "pair": False, "yes": False, "offline": False}
    return argparse.Namespace(**{**base, **kw})


def config_raw(home: Path) -> dict:
    return yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))


def files_containing(root: Path, needle: str) -> list[str]:
    return sorted(p.name for p in root.rglob("*") if p.is_file() and needle.encode() in p.read_bytes())


# ------------------------------------------------------------------ 비밀 저장
def test_secret_store_prefers_keychain_and_falls_back_to_600_file(ohbuba_home, keyring):
    store = SecretStore(KeyringBackend(keyring), ohbuba_home / "secrets")
    assert store.save(TELEGRAM_TOKEN, TOKEN) == KEYCHAIN
    assert store.load(TELEGRAM_TOKEN) == (TOKEN, KEYCHAIN) and not (ohbuba_home / "secrets").exists()
    broken = SecretStore(KeyringBackend(FakeKeyring(fail_set=True)), ohbuba_home / "secrets")
    assert broken.save(TELEGRAM_TOKEN, TOKEN) == FILE
    assert broken.load(TELEGRAM_TOKEN) == (TOKEN, FILE)
    if POSIX:
        assert (ohbuba_home / "secrets").stat().st_mode & 0o777 == 0o600
        assert broken.file.mode_ok() is True
    assert store.delete(TELEGRAM_TOKEN) == [KEYCHAIN, FILE]
    assert store.load(TELEGRAM_TOKEN) == (None, None) and not (ohbuba_home / "secrets").exists()


def test_mask_shows_only_first_four_chars():
    assert mask(TOKEN) == TOKEN[:4] + "…" and mask("short") == "…" and mask(None) == "…"


@pytest.fixture
def no_known_secrets():
    """가림 목록(전역)을 비우고 끝나면 되돌린다. 같은 프로세스의 다른 시험이 BotApi(TOKEN)을 만들면 토큰이 목록에 남아
    '모양으로 가리기'가 아니라 '알려진 값 가리기'가 먼저 걸려 이름표가 달라진다(병렬 실행 순서에 따라 실패했다)."""
    saved = set(secrets._known)
    secrets.clear_known()
    yield
    secrets.clear_known()
    secrets._known.update(saved)


def test_telegram_token_shape_is_redacted(no_known_secrets):
    assert TOKEN not in redact(f"토큰은 {TOKEN} 입니다") and "[비밀:텔레그램토큰]" in redact(f"가{TOKEN}")


def test_known_telegram_token_is_redacted_too(no_known_secrets):
    secrets.add_known(TOKEN)  # BotApi가 하는 일: 알려진 값은 모양과 상관없이 가려진다
    assert TOKEN not in redact(f"토큰은 {TOKEN} 입니다") and TOKEN not in redact(f"가{TOKEN}")


# ------------------------------------------------------------------ 설정 고쳐 쓰기
def test_config_update_keeps_unknown_keys_and_makes_backup(ohbuba_home):
    path = ohbuba_home / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("future_key: 1\nchannels:\n  web:\n    port: 9000\n", encoding="utf-8")
    config_store.update({"channels.telegram.enabled": True})
    raw = config_raw(ohbuba_home)
    assert raw["future_key"] == 1 and raw["channels"]["web"]["port"] == 9000
    assert raw["channels"]["telegram"]["enabled"] is True and raw["config_version"] == 13
    assert "future_key" in (ohbuba_home / "config.yaml.bak").read_text(encoding="utf-8")


def test_config_update_rejects_bad_values_unknown_keys_and_remote_changes(ohbuba_home):
    config_store.update({"channels.web.port": 9001})
    before = (ohbuba_home / "config.yaml").read_text(encoding="utf-8")
    with pytest.raises(ConfigError):
        config_store.update({"channels.web.port": 70000})
    with pytest.raises(ConfigError):
        config_store.update({"telegram_bot_token": TOKEN})  # 스키마에 없는 항목(비밀)은 쓸 수 없다
    with pytest.raises(ConfigError) as info:
        config_store.update({"channels.telegram.allowed_user_ids": [1]}, remote=True)
    assert "이 컴퓨터에서 변경하세요" in info.value.format()
    with pytest.raises(ConfigError):
        config_store.update({"approvals.approve_high_risk_remote": True}, remote=True)
    assert (ohbuba_home / "config.yaml").read_text(encoding="utf-8") == before
    config_store.update({"ui.theme": "dark"}, remote=True)  # 원격 변경 가능으로 선언된 항목
    assert config_raw(ohbuba_home)["ui"]["theme"] == "dark"


# ------------------------------------------------------------------ connect telegram
def test_connect_telegram_end_to_end_with_keychain(server, ohbuba_home, keyring):
    ctx = make_ctx(server, ohbuba_home, keyring)
    assert run_local_command("connect", args(), ctx) == 0
    out = ctx.out.getvalue()
    raw = config_raw(ohbuba_home)
    assert raw["channels"]["telegram"] == {"enabled": True, "allowed_user_ids": [str(USER)], "locked": False}
    assert keyring.values[("ohbuba", TELEGRAM_TOKEN)] == TOKEN
    assert "봇 확인: @ohbuba_fake_bot" in out and "연결됨" in out and "https://t.me/ohbuba_fake_bot?start=" in out
    assert server.texts(USER) == [PAIRED_TEXT]
    assert TOKEN not in out and files_containing(ohbuba_home, TOKEN) == []  # 어떤 파일에도 평문 없음


def test_connect_telegram_without_keychain_uses_only_the_600_file(server, ohbuba_home):
    ctx = make_ctx(server, ohbuba_home, None)
    assert run_local_command("connect", args(), ctx) == 0
    assert files_containing(ohbuba_home, TOKEN) == ["secrets"]
    assert TOKEN not in ctx.out.getvalue() and "pip install 'ohbuba[channels]'" in ctx.out.getvalue()
    if POSIX:
        assert (ohbuba_home / "secrets").stat().st_mode & 0o777 == 0o600


def test_connect_telegram_bad_token_saves_nothing(server, ohbuba_home, keyring):
    ctx = make_ctx(server, ohbuba_home, keyring, secret="999:" + "y" * 35)
    assert run_local_command("connect", args(), ctx) == 1
    assert keyring.values == {} and not (ohbuba_home / "config.yaml").exists()
    assert "오류 401" in ctx.out.getvalue()


def test_connect_telegram_code_expires_and_nothing_is_allowed(server, ohbuba_home, keyring):
    ctx = make_ctx(server, ohbuba_home, keyring, push_code=False)
    assert run_local_command("connect", args(), ctx) == 1
    raw = config_raw(ohbuba_home) if (ohbuba_home / "config.yaml").exists() else {}
    assert not raw.get("channels", {}).get("telegram", {}).get("allowed_user_ids")
    assert "연결되지 않았습니다" in ctx.out.getvalue() and server.texts() == []


def test_connect_telegram_unlocks_with_saved_token(server, ohbuba_home, keyring):
    keyring.values[("ohbuba", TELEGRAM_TOKEN)] = TOKEN
    config_store.update({"channels.telegram.enabled": True, "channels.telegram.allowed_user_ids": [str(USER)],
                         "channels.telegram.locked": True})
    ctx = make_ctx(server, ohbuba_home, keyring)
    assert run_local_command("connect", args(), ctx) == 0
    assert ctx.asked == [] and config_raw(ohbuba_home)["channels"]["telegram"]["locked"] is False
    assert "잠금을 풀었습니다" in ctx.out.getvalue() and TOKEN[:4] + "…" in ctx.out.getvalue()


def test_connect_web_choice_sets_lan(server, ohbuba_home):
    ctx = make_ctx(server, ohbuba_home, None, answers="2\n")
    assert run_local_command("connect", args(channel="web"), ctx) == 0
    web = config_raw(ohbuba_home)["channels"]["web"]
    assert web == {"enabled": True, "lan": True} and "ohbuba web --lan" in ctx.out.getvalue()


def test_unknown_channel_is_refused(server, ohbuba_home):
    ctx = make_ctx(server, ohbuba_home, None)
    assert run_local_command("connect", args(channel="slack"), ctx) == 2


# ------------------------------------------------------------------ channels, disconnect
def test_channels_lists_state_with_masked_token(server, ohbuba_home, keyring):
    keyring.values[("ohbuba", TELEGRAM_TOKEN)] = TOKEN
    config_store.update({"channels.telegram.enabled": True, "channels.telegram.allowed_user_ids": [str(USER)]})
    ctx = make_ctx(server, ohbuba_home, keyring)
    assert run_local_command("channels", args(), ctx) == 0
    out = ctx.out.getvalue()
    assert "telegram: 연결됨, 허용 사용자 1명" in out and TOKEN[:4] + "…" in out and TOKEN not in out
    assert "web: 켜짐" in out


def test_disconnect_telegram_deletes_token_and_allowlist(server, ohbuba_home, keyring):
    keyring.values[("ohbuba", TELEGRAM_TOKEN)] = TOKEN
    config_store.update({"channels.telegram.enabled": True, "channels.telegram.allowed_user_ids": [str(USER)]})
    ctx = make_ctx(server, ohbuba_home, keyring, answers="n\n")
    assert run_local_command("disconnect", args(), ctx) == 1 and keyring.values  # 묻고 거절하면 그대로
    ctx = make_ctx(server, ohbuba_home, keyring)
    assert run_local_command("disconnect", args(yes=True), ctx) == 0
    assert keyring.values == {}
    assert config_raw(ohbuba_home)["channels"]["telegram"] == {"enabled": False, "allowed_user_ids": [],
                                                                "locked": False}


# ------------------------------------------------------------------ doctor
def levels(checks, name):
    return [c.level for c in checks if c.name == name]


def test_every_schema_check_name_has_a_doctor_check():
    names = {s.check for s in config_schema.SETTINGS if s.check}
    assert names <= set(CHECKS)


def test_doctor_passes_on_good_setup(server, ohbuba_home, keyring):
    keyring.values[("ohbuba", TELEGRAM_TOKEN)] = TOKEN
    config_store.update({"channels.telegram.enabled": True, "channels.telegram.allowed_user_ids": [str(USER)],
                         "channels.web.port": 0 + 18765})
    checks = run_doctor(make_ctx(server, ohbuba_home, keyring))
    assert not [c for c in checks if c.level == FAIL]
    assert levels(checks, "토큰 유효") == [OK] and levels(checks, "폴링") == [OK]


def test_doctor_finds_broken_port(server, ohbuba_home):
    (ohbuba_home).mkdir(parents=True, exist_ok=True)
    (ohbuba_home / "config.yaml").write_text("channels:\n  web:\n    port: 70000\n", encoding="utf-8")
    ctx = make_ctx(server, ohbuba_home, None)
    assert run_local_command("doctor", args(offline=True), ctx) == 1
    assert "[실패] 설정 검증" in ctx.out.getvalue() and "channels.web.port" in ctx.out.getvalue()


@pytest.mark.skipif(not POSIX, reason="Windows는 POSIX 권한(600)을 확인하지 않는다")
def test_doctor_finds_loose_secret_file(server, ohbuba_home):
    store = SecretStore(None, ohbuba_home / "secrets")
    store.save(TELEGRAM_TOKEN, TOKEN)
    os.chmod(ohbuba_home / "secrets", 0o644)
    config_store.update({"channels.telegram.enabled": True, "channels.telegram.allowed_user_ids": [str(USER)]})
    ctx = make_ctx(server, ohbuba_home, None)
    ctx.offline = True
    checks = run_doctor(ctx)
    assert levels(checks, "토큰 저장 위치") == [FAIL]


def test_doctor_finds_token_in_config_and_invalid_token(server, ohbuba_home, keyring):
    keyring.values[("ohbuba", TELEGRAM_TOKEN)] = "555:" + "z" * 35  # 서버가 모르는 토큰
    config_store.update({"channels.telegram.enabled": True})
    with (ohbuba_home / "config.yaml").open("a", encoding="utf-8") as fh:
        fh.write(f"# token {TOKEN}\n")
    checks = run_doctor(make_ctx(server, ohbuba_home, keyring))
    assert levels(checks, "config.yaml 비밀") == [FAIL]
    assert levels(checks, "토큰 유효") == [FAIL]
    assert levels(checks, "허용 사용자") == ["경고"]


def test_doctor_reports_polling_conflict(server, ohbuba_home, keyring):
    keyring.values[("ohbuba", TELEGRAM_TOKEN)] = TOKEN
    config_store.update({"channels.telegram.enabled": True, "channels.telegram.allowed_user_ids": [str(USER)]})
    server.fail_next["getUpdates"] = [(409, "Conflict: terminated by other getUpdates request", None)]
    checks = run_doctor(make_ctx(server, ohbuba_home, keyring))
    assert levels(checks, "폴링") == ["경고"]


# ------------------------------------------------------------------ CLI
def test_cli_subcommands_come_from_the_command_registry(ohbuba_home, monkeypatch):
    monkeypatch.setattr("ohbuba.secret_store.system_keyring", lambda: None)
    out, err = io.StringIO(), io.StringIO()
    assert main(["channels"], stdout=out, stderr=err, stdin=io.StringIO()) == 0
    assert "telegram: 꺼짐, 토큰 없음" in out.getvalue()
    out = io.StringIO()
    assert main(["doctor", "--offline"], stdout=out, stderr=err, stdin=io.StringIO()) == 0
    assert "[통과] 설정 검증" in out.getvalue()


def test_print_qr_uses_qrcode_when_installed(monkeypatch):
    drawn: list[str] = []

    class QR:
        def __init__(self, border=4):
            self.data = ""

        def add_data(self, data):
            self.data = data

        def make(self, fit=True):
            pass

        def print_ascii(self, out=None, tty=False, invert=False):
            drawn.append(self.data)
            out.write("QR\n")

    monkeypatch.setitem(sys.modules, "qrcode", types.SimpleNamespace(QRCode=QR))
    buf = io.StringIO()
    assert print_qr("https://t.me/x?start=1", buf) is True and drawn == ["https://t.me/x?start=1"]
    monkeypatch.setitem(sys.modules, "qrcode", None)
    assert print_qr("https://t.me/x?start=1", io.StringIO()) is False


# ------------------------------------------------------------------ 채널 명령, 실행 중 Telegram
class FakeKernel:
    def status_info(self):
        return "info"


def test_channel_commands_registered_with_declared_security(monkeypatch):
    monkeypatch.setattr("ohbuba.channel_commands.format_status_command", lambda info: f"상태:{info}")
    gw = Gateway(clock=FakeClock())
    register_channel_commands(gw, FakeKernel())
    assert set(gw.commands.names()) == {"정리", "검토", "프로필", "기억", "재개", "예약", "스킬", "도구", "상태", "중지", "new", "stop", "model", "models"}
    assert all(e.declared and e.security.remote_changeable for e in gw.commands.entries())
    assert gw.commands.get("상태").obj("", channel="telegram") == "상태:info"
    assert gw.commands.get("중지").obj("", channel="telegram") == NOTHING_TO_STOP
    assert gw.commands.get("정리").obj("", channel="telegram", user_id="1") == ""
    assert gw.queue.running.text == "/정리" and gw.queue.running.channel == "telegram"
    assert gw.commands.get("중지").obj("", channel="telegram") == STOP_TEXT and gw.stop_requested


def test_attach_telegram_needs_enabled_token_and_user_and_persists_lock(server, ohbuba_home, keyring):
    store = SecretStore(KeyringBackend(keyring), ohbuba_home / "secrets")
    err = io.StringIO()
    factory = lambda value: BotApi(value, base_url=server.base_url)  # noqa: E731
    gw = Gateway(clock=FakeClock())
    assert attach_telegram(load_config(), gw, err, store=store, api_factory=factory) is None  # 꺼짐
    config_store.update({"channels.telegram.enabled": True})
    assert attach_telegram(load_config(), gw, err, store=store, api_factory=factory) is None
    assert "토큰이 없습니다" in err.getvalue()
    keyring.values[("ohbuba", TELEGRAM_TOKEN)] = TOKEN
    assert attach_telegram(load_config(), gw, err, store=store, api_factory=factory) is None
    assert "아직 폰과 연결되지 않았습니다" in err.getvalue()
    config_store.update({"channels.telegram.allowed_user_ids": [str(USER)]})
    tg = attach_telegram(load_config(), gw, err, store=store, api_factory=factory, poll_timeout=0)
    assert gw.channels.get("telegram").security.trust == "low" and not tg.locked
    tg.bind(gw)
    tg.handle_update({"message": {"date": 0, "text": "/잠금", "from": {"id": USER},
                                  "chat": {"id": USER, "type": "private"}}})
    assert config_raw(ohbuba_home)["channels"]["telegram"]["locked"] is True  # 재시작 뒤에도 잠금 유지
    gw2 = Gateway(clock=FakeClock())
    assert attach_telegram(load_config(), gw2, err, store=store, api_factory=factory).locked is True
