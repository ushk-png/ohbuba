"""설정 명령(C4): `ohbuba connect <채널>`, `ohbuba channels`, `ohbuba disconnect <채널>`, `ohbuba doctor`.

- 명령은 명령 등록부(`LOCAL_COMMANDS`)에 이름으로 등록하고 CLI가 그 등록부에서 하위 명령을 만든다.
  모두 이 컴퓨터에서만 쓰는 명령이다(원격 변경 불가).
- 채널별 절차는 채널 설정 등록부(`CHANNEL_SETUPS`)에 이름으로 등록한다. 새 채널은 항목 하나를 더하면 된다.
- 봇 토큰은 터미널 숨김 입력으로만 받고, 화면에는 앞 4자만 보인다. config.yaml에는 쓰지 않는다.
- 페어링 코드는 이 터미널에만 보인다.
"""

from __future__ import annotations

import argparse
import getpass as getpass_module
import ntpath
import os
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from ohbuba import config_store, telegram_auto_password, telegram_lock
from ohbuba.clock import Clock, SystemClock
from ohbuba.config import Config, load_config
from ohbuba.config_schema import SETTINGS
from ohbuba.errors import OhbubaError
from ohbuba.gateway.registry import Registry, SecurityDecl
from ohbuba.gateway.telegram import BotApi, Pairing, TelegramAdapter, TelegramError, deep_link
from ohbuba.safety.secrets import redact
from ohbuba.secret_store import FILE, LABELS, TELEGRAM_TOKEN, SecretStore, mask

LOCAL_SECURITY = SecurityDecl(trust="high", risk="medium", remote_changeable=False)
OK, WARN, FAIL = "통과", "경고", "실패"


@dataclass
class SetupContext:
    out: TextIO
    inp: TextIO
    config_path: Path | None = None
    getpass: Callable[[str], str] = getpass_module.getpass
    store: SecretStore | None = None
    api_factory: Callable[[str], BotApi] | None = None
    clock: Clock = field(default_factory=SystemClock)
    sleep: Callable[[float], None] = time.sleep
    poll_timeout: int = 10
    qr: Callable[[str, TextIO], bool] | None = None
    rebuild_index: bool = False  # doctor --rebuild-index: 세션 색인을 기록에서 다시 만듦
    offline: bool = False  # doctor --offline: Telegram 서버에 묻는 점검을 건너뜀

    def secret_store(self) -> SecretStore:
        if self.store is None:
            self.store = SecretStore()
        return self.store

    def api(self, token: str) -> BotApi:
        return (self.api_factory or (lambda value: BotApi(value, timeout=self.poll_timeout + 15)))(token)

    def say(self, text: str = "") -> None:
        self.out.write(text + "\n")
        self.out.flush()

    def ask(self, prompt: str) -> str:
        self.out.write(prompt)
        self.out.flush()
        return self.inp.readline().strip()

    def config(self) -> Config:
        return load_config(self.config_path)

    def update(self, changes: dict[str, Any]) -> None:
        config_store.update(changes, path=self.config_path)


@dataclass
class Check:
    level: str
    name: str
    message: str
    hint: str = ""


def print_qr(text: str, out: TextIO) -> bool:
    """터미널에 QR을 그린다. qrcode 라이브러리가 없으면 False(링크와 코드만 보인다)."""
    try:
        import qrcode
    except ImportError:
        return False
    qr = qrcode.QRCode(border=1)
    qr.add_data(text)
    qr.make(fit=True)
    qr.print_ascii(out=out, invert=True)
    return True


def port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host if host != "0.0.0.0" else "", port))
        except OSError:
            return True
    return False


class _NullInbox:
    """페어링 중에는 메시지를 실행하지 않는다."""

    session_id = ""

    def submit(self, event: Any) -> str:
        return "ignored"


# ================================================================== 채널별 절차
class WebSetup:
    title = "웹 화면"

    def connect(self, ctx: SetupContext, args: argparse.Namespace) -> int:
        cfg = ctx.config().raw["channels"]["web"]
        ctx.say("웹 화면을 어디서 열지 고르세요.")
        ctx.say("  1) 이 컴퓨터에서만(기본, 위험 낮음)")
        ctx.say("  2) 같은 와이파이의 폰이나 다른 기기에서(http라 암호화되지 않습니다. 믿을 수 있는 망에서만)")
        ctx.say("  3) 개인 VPN·터널로(OhBuba는 이 컴퓨터에만 열고, 암호화는 VPN이 맡습니다. 터널 설정 책임은 사용자)")
        choice = ctx.ask("번호 [1]: ") or "1"
        if choice not in ("1", "2", "3"):
            ctx.say("1, 2, 3 중에서 고르세요. 바꾸지 않았습니다.")
            return 1
        lan = choice == "2"
        ctx.update({"channels.web.enabled": True, "channels.web.lan": lan})
        host, port = str(cfg["host"]), int(cfg["port"])
        if port_in_use(host, port):
            ctx.say(f"포트 {port}는 이미 쓰는 중입니다. `ohbuba web`이 다음 빈 포트를 골라 주소를 보여 줍니다.")
        ctx.say("저장했습니다. 켜려면: " + ("ohbuba web --lan" if lan else "ohbuba web"))
        if choice == "3":
            ctx.say("VPN이나 터널은 이 컴퓨터의 127.0.0.1 주소로 연결하세요. 인터넷에 포트를 직접 열지 마세요.")
        ctx.say("이 컴퓨터에서는 주소만 열면 됩니다(다른 기기는 토큰이 붙은 주소가 필요합니다). 연결 설정은 이 컴퓨터에서만 바꿀 수 있습니다.")
        return 0

    def status(self, ctx: SetupContext, config: Config) -> str:
        cfg = config.raw["channels"]["web"]
        if not cfg.get("enabled"):
            return "꺼짐"
        mode = "같은 와이파이 허용(--lan)" if cfg.get("lan") else "이 컴퓨터에서만"
        return f"켜짐, {cfg['host']}:{cfg['port']}, {mode}. 켜기: ohbuba web"

    def disconnect(self, ctx: SetupContext, args: argparse.Namespace) -> int:
        ctx.update({"channels.web.enabled": False, "channels.web.lan": False})
        ctx.say("웹 화면을 껐습니다(같은 와이파이 허용도 껐습니다). 다시 켜려면 `ohbuba connect web`.")
        return 0

    def doctor(self, ctx: SetupContext, config: Config) -> list[Check]:
        return []


class TelegramSetup:
    title = "Telegram"

    def connect(self, ctx: SetupContext, args: argparse.Namespace) -> int:
        config = ctx.config()
        tg = config.raw["channels"]["telegram"]
        store = ctx.secret_store()
        token, where = store.load(TELEGRAM_TOKEN)
        new_token = bool(getattr(args, "new_token", False)) or not token
        if new_token:
            ctx.say("Telegram 봇 만들기:")
            ctx.say("  1) 폰의 Telegram에서 @BotFather를 열고 /newbot 을 보냅니다.")
            ctx.say("  2) 봇 이름과 사용자 이름(끝이 bot)을 정합니다.")
            ctx.say("  3) BotFather가 준 토큰을 아래에 붙여넣습니다. 채팅이나 다른 곳에는 붙이지 마세요.")
            token = ctx.getpass("봇 토큰(입력해도 화면에 보이지 않습니다): ").strip()
            if not token:
                ctx.say("토큰이 비어 있어 끝냅니다. 바꾼 것은 없습니다.")
                return 1
        else:
            ctx.say(f"저장된 토큰을 씁니다({LABELS[where]}, {mask(token)}). 새로 넣으려면 --new-token")
        api = ctx.api(token)
        try:
            me = api.call("getMe") or {}
        except TelegramError as exc:
            ctx.say(f"토큰을 확인하지 못했습니다(오류 {exc.code}). 토큰이 틀렸거나 재발급되었으면 BotFather에서 확인하세요.")
            return 1
        username = str(me.get("username") or "")
        ctx.say(f"봇 확인: @{username}")
        if new_token:
            where = store.save(TELEGRAM_TOKEN, token)
            ctx.say(f"토큰을 {LABELS[where]}에 저장했습니다({mask(token)}).")
            if where == FILE:
                ctx.say("  OS 보안 저장소를 쓰려면 keyring을 설치하세요: pip install 'ohbuba[channels]'")
        if tg.get("locked"):
            telegram_lock.unlock(ctx.config_path)
            ctx.say("잠금을 풀었습니다. 다시 Telegram으로 쓸 수 있습니다.")
        allowed = [str(u) for u in tg.get("allowed_user_ids") or []]
        if allowed and not getattr(args, "pair", False):
            ctx.update({"channels.telegram.enabled": True})
            ctx.say(f"이미 연결된 사용자가 {len(allowed)}명 있습니다. 다른 기기를 연결하려면 --pair")
            self._policy(ctx, config)
            return 0
        paired = self._pair(ctx, config, api, username, allowed)
        if not paired:
            ctx.say("연결되지 않았습니다(코드 만료 또는 3번 실패로 폐기). 다시 실행하세요.")
            return 1
        ctx.update({"channels.telegram.enabled": True, "channels.telegram.allowed_user_ids": paired,
                    "channels.telegram.locked": False})
        ctx.say(f"연결됨: 허용 사용자 {len(paired)}명. 폰에 연결 메시지가 갔는지 확인하세요.")
        self._policy(ctx, config)
        return 0

    def _pair(self, ctx: SetupContext, config: Config, api: BotApi, username: str,
              allowed: list[str]) -> list[str] | None:
        p = config.raw["pairing"]
        pairing = Pairing(ctx.clock, digits=int(p["code_digits"]), ttl_min=float(p["code_ttl_min"]),
                          max_attempts=int(p["max_attempts"]))
        done: list[str] = []
        adapter = TelegramAdapter(api, clock=ctx.clock, allowed_user_ids=allowed, pairing=pairing,
                                  poll_timeout=ctx.poll_timeout, on_paired=done.append)
        adapter.bind(_NullInbox())
        adapter.prepare()  # 밀린 업데이트를 버린다
        code = pairing.new_code()
        link = deep_link(username, code)
        ctx.say("")
        ctx.say("알아 둘 것: 대화와 파일은 Telegram 서버를 거칩니다. 민감한 파일은 이 컴퓨터의 웹 화면에서 올리세요.")
        ctx.say("Telegram 2단계 인증을 켜 두기를 권합니다. 급할 때는 폰에서 /잠금 으로 채널을 멈출 수 있습니다.")
        ctx.say("")
        ctx.say(f"폰에서 이 링크를 열고 [시작]을 누르세요: {link}")
        if not (ctx.qr or print_qr)(link, ctx.out):
            ctx.say("(QR을 보려면 qrcode를 설치하세요: pip install 'ohbuba[channels]')")
        ctx.say(f"또는 봇 채팅에 직접 입력: /start {code}")
        ctx.say(f"코드는 {p['code_ttl_min']}분 동안 유효하고 {p['max_attempts']}번 틀리면 폐기됩니다. 기다리는 중…")
        try:
            while pairing.active and not done:
                if adapter.poll_once() == 0:
                    ctx.sleep(0.2)
        except TelegramError as exc:
            ctx.say(f"Telegram 연결 오류(오류 {exc.code}). 다른 곳(ohbuba web)이 같은 봇을 폴링 중이면 끄고 다시 하세요.")
            return None
        finally:
            pairing.discard()
        return adapter.allowed_user_ids if done else None

    def _policy(self, ctx: SetupContext, config: Config) -> None:
        a = config.raw["approvals"]
        chars = int(a["confirm_hash_chars"])
        ctx.say("승인 정책(바꾸려면 이 컴퓨터의 config.yaml approvals.*):")
        ctx.say("  - 고위험 작업(삭제, 재시작, 관리자 권한 등): 컴퓨터"
                + ("와 Telegram에서 승인" if config.raw["channels"]["telegram"]["approve_high_risk"] else "에서만 승인")
                + (" — 지금은 원격 승인도 허용(approve_high_risk_remote)" if a["approve_high_risk_remote"] else ""))
        ctx.say("  - 외부 행동(푸시, 발송): " + (f"버튼 뒤 해시 앞 {chars}자 입력" if chars else "버튼 한 번"))
        ctx.say("Telegram은 `ohbuba web`이 켜져 있는 동안 함께 동작합니다. "
                "웹 화면이 이미 켜져 있으면 설정 > 연결에서 [다시 연결]을 누르세요(다음에 켤 때는 저절로 함께 켜집니다).")

    def status(self, ctx: SetupContext, config: Config) -> str:
        tg = config.raw["channels"]["telegram"]
        token, where = ctx.secret_store().load(TELEGRAM_TOKEN)
        users = len(tg.get("allowed_user_ids") or [])
        stored = f"토큰 {LABELS[where]}({mask(token)})" if token else "토큰 없음"
        if not tg.get("enabled"):
            return f"꺼짐, {stored}"
        if not token:
            return "오류: 켜져 있지만 토큰 없음(ohbuba connect telegram)"
        if not users:
            return f"아직 연결되지 않음(허용 사용자 0명), {stored}"
        state = "잠금 중(다시 열기: ohbuba connect telegram)" if tg.get("locked") else "연결됨"
        return f"{state}, 허용 사용자 {users}명, {stored}"

    def disconnect(self, ctx: SetupContext, args: argparse.Namespace) -> int:
        if not getattr(args, "yes", False):
            answer = ctx.ask("Telegram 연결을 끊고 허용 목록과 저장된 토큰을 지울까요? [y/N]: ")
            if answer.lower() not in ("y", "yes", "예", "ㅇ"):
                ctx.say("그만뒀습니다. 바꾼 것은 없습니다.")
                return 1
        removed = ctx.secret_store().delete(TELEGRAM_TOKEN)
        ctx.update({"channels.telegram.enabled": False, "channels.telegram.allowed_user_ids": [],
                    "channels.telegram.locked": False})
        where = ", ".join(LABELS[w] for w in removed) or "저장된 토큰 없음"
        ctx.say(f"Telegram 연결을 끊었습니다. 허용 목록을 비우고 토큰을 지웠습니다({where}).")
        ctx.say("토큰이 새었을 수 있으면 BotFather에서 /revoke 로 재발급하세요.")
        return 0

    def doctor(self, ctx: SetupContext, config: Config) -> list[Check]:
        tg = config.raw["channels"]["telegram"]
        store = ctx.secret_store()
        token, where = store.load(TELEGRAM_TOKEN)
        checks: list[Check] = []
        if not tg.get("enabled") and not token:
            return [Check(OK, "Telegram", "꺼져 있음")]
        if not token:
            return [Check(FAIL, "Telegram 토큰", "켜져 있지만 저장된 토큰이 없습니다", "ohbuba connect telegram")]
        if where == FILE:
            mode = store.file.mode_ok()
            if mode is False:
                checks.append(Check(FAIL, "토큰 저장 위치", "비밀 파일 권한이 느슨합니다(다른 사용자가 읽을 수 있음)",
                                    "chmod 600 ~/.ohbuba/secrets"))
            elif mode is None:
                checks.append(Check(WARN, "토큰 저장 위치", "비밀 파일(Windows라 권한을 확인하지 않음)"))
            else:
                checks.append(Check(OK, "토큰 저장 위치", "비밀 파일, 소유자만 읽기(600)"))
            if store.keychain is None:
                checks.append(Check(WARN, "OS 보안 저장소", "쓸 수 없음(keyring 없음 또는 저장소 없음)",
                                    "pip install 'ohbuba[channels]' 뒤 ohbuba connect telegram --new-token"))
        else:
            checks.append(Check(OK, "토큰 저장 위치", f"{LABELS[where]}({mask(token)})"))
        if ctx.offline:
            checks.append(Check(WARN, "토큰 유효", "건너뜀(--offline)"))
            return checks
        api = ctx.api(token)
        try:
            api.call("getMe")
            checks.append(Check(OK, "토큰 유효", "봇 확인됨"))
        except TelegramError as exc:
            hint = "BotFather에서 토큰을 확인하거나 재발급한 뒤 ohbuba connect telegram --new-token"
            checks.append(Check(FAIL, "토큰 유효", f"확인 실패(오류 {exc.code})", hint))
            return checks
        try:
            api.call("getUpdates", {"timeout": 0, "limit": 1})  # offset 없이: 업데이트를 확인 처리하지 않는다
            checks.append(Check(OK, "폴링", "getUpdates 응답 정상"))
        except TelegramError as exc:
            if exc.code == 409:
                checks.append(Check(WARN, "폴링", "다른 곳에서 같은 봇을 폴링 중이거나 웹훅이 걸려 있습니다",
                                    "ohbuba web이 켜져 있으면 정상. 아니면 같은 토큰을 쓰는 다른 프로그램을 끄세요"))
            else:
                checks.append(Check(FAIL, "폴링", f"실패(오류 {exc.code})", "네트워크를 확인하세요"))
        return checks


CHANNEL_SETUPS = Registry("channel_setup")
CHANNEL_SETUPS.register("web", WebSetup(), security=LOCAL_SECURITY)
CHANNEL_SETUPS.register("telegram", TelegramSetup(), security=LOCAL_SECURITY)


def _setup(ctx: SetupContext, name: str) -> Any:
    entry = CHANNEL_SETUPS.get(name)
    if entry is None:
        ctx.say(f"알 수 없는 채널: {name}. 쓸 수 있는 채널: {', '.join(CHANNEL_SETUPS.names())}")
    return entry.obj if entry else None


# ================================================================== 설정 점검(doctor)
def _check_port(ctx: SetupContext, config: Config, setting: Any, value: Any) -> list[Check]:
    host = str(config.raw["channels"]["web"]["host"])
    if port_in_use(host, int(value)):
        return [Check(WARN, "포트", f"{value}번은 이미 쓰는 중입니다",
                      "ohbuba web이 켜져 있으면 정상. 아니면 ohbuba web이 다음 빈 포트를 고릅니다")]
    return [Check(OK, "포트", f"{value}번 사용 가능")]


def _check_web_bind(ctx: SetupContext, config: Config, setting: Any, value: Any) -> list[Check]:
    web = config.raw["channels"]["web"]
    if str(value) in ("127.0.0.1", "localhost", "::1"):
        mode = "(실행 때 --lan이면 같은 와이파이에도 열림)" if not web.get("lan") else "(lan: true라 같은 와이파이에도 열림)"
        return [Check(OK, "웹 바인딩 주소", f"{value} {mode}")]
    if not web.get("lan"):
        return [Check(WARN, "웹 바인딩 주소", f"{value}: 이 컴퓨터 밖에서도 닿을 수 있는 주소입니다",
                      "이 컴퓨터에서만 쓰려면 channels.web.host를 127.0.0.1로 두세요")]
    return [Check(OK, "웹 바인딩 주소", f"{value}(같은 와이파이 허용)")]


def _check_allowed_users(ctx: SetupContext, config: Config, setting: Any, value: Any) -> list[Check]:
    if not config.raw["channels"]["telegram"].get("enabled"):
        return []
    if not value:
        return [Check(WARN, "허용 사용자", "아직 연결되지 않음(0명)", "ohbuba connect telegram")]
    return [Check(OK, "허용 사용자", f"{len(value)}명")]


def _check_attachments(ctx: SetupContext, config: Config, setting: Any, value: Any) -> list[Check]:
    """첨부 폴더: 권한(소유자 전용), 사용 용량, 보관 기간이 지난 파일 수, PDF 추출 도구 설치 여부."""
    import importlib.util
    import sys
    import time as _time

    from ohbuba.attachments.names import uploads_root

    out: list[Check] = []
    root = uploads_root()
    days = int(config.raw.get("attachments", {}).get("keep_days", 30))
    if root.is_dir():
        files = [f for f in root.rglob("*") if f.is_file()]
        total = sum(f.stat().st_size for f in files)
        old = sum(1 for f in files if f.stat().st_mtime < _time.time() - days * 86400)
        loose = sys.platform != "win32" and any((d.stat().st_mode & 0o077) for d in [root, *[x for x in root.iterdir() if x.is_dir()]])
        out.append(Check(WARN if loose else OK, "첨부 폴더 권한", "다른 사용자가 열 수 있는 권한이 있음" if loose else "소유자 전용",
                         f"chmod -R go-rwx {root}" if loose else ""))
        out.append(Check(WARN if old else OK, "첨부 보관", f"{len(files)}개, {total // 1024}KB, 보관 기간({days}일) 지난 파일 {old}개",
                         "ohbuba를 다시 켜면 지난 파일을 지웁니다" if old else ""))
    else:
        out.append(Check(OK, "첨부 폴더", "아직 첨부한 파일이 없음"))
    if importlib.util.find_spec("pypdf") is None:
        out.append(Check(WARN, "PDF 글자 추출", "pypdf가 설치되어 있지 않음(PDF만 못 읽음)", "pip install 'ohbuba[attachments]'"))
    else:
        out.append(Check(OK, "PDF 글자 추출", "pypdf 설치됨"))
    return out


# 설정 스키마의 `check` 이름 → 점검 함수. 스키마에 점검 이름을 붙이면 doctor가 이 표에서 찾는다
CHECKS: dict[str, Callable[[SetupContext, Config, Any, Any], list[Check]]] = {
    "port": _check_port,
    "web_bind": _check_web_bind,
    "allowed_users": _check_allowed_users,
    "attachments_dir": _check_attachments,
}


def _get(raw: dict[str, Any], path: str) -> Any:
    node: Any = raw
    for key in path.split("."):
        node = node[key]
    return node


def connect_flow(ctx: SetupContext | None = None):
    """웹과 CLI가 같이 부르는 비대화형 연결 절차. CLI 대화형은 그대로 둔다."""
    from ohbuba.connect_flow import ConnectFlow
    return ConnectFlow(ctx)


def _backup_cleanup_check(config: Config) -> Check:
    """보존 기간이 지난 비git 편집 백업을 보여 주기만 한다. 지우는 일은 하루 한 번 도는 정리가 한다(점검 B S9)."""
    from ohbuba.config import ohbuba_home
    from ohbuba.safety import backup
    days = int(config.raw.get("safety", {}).get("backup_retention_days", 7))
    old = backup.expired(ohbuba_home(), days)
    return Check(OK, "편집 백업", f"{days}일이 지난 백업 {len(old)}개(다음 정리 때 지움)" + (": " + ", ".join(old) if old else ""))


def _login_check(provider: str = "xai") -> Check:
    """xAI 로그인 토큰이 있는지, 쓸 수 있는지 본다. 토큰 값은 보이지 않는다(점검 B D5)."""
    from ohbuba import auth
    token = auth.load_token()
    if token is None:
        if provider != "xai":
            return Check(OK, "xAI 로그인", "쓰지 않음(다른 공급자를 씀)")
        return Check(WARN, "xAI 로그인", "로그인되어 있지 않음", auth.login_command())
    if token.is_fresh(auth.now_ms(), margin_ms=0):
        return Check(OK, "xAI 로그인", "로그인됨")
    if token.refresh:
        return Check(OK, "xAI 로그인", "로그인됨(만료된 토큰은 실행할 때 새로 받음)")
    return Check(WARN, "xAI 로그인", "로그인이 만료됨", auth.login_command())


def _claude_check(provider: str) -> Check:
    """Claude Code의 설치, 버전, 로그인 방식, 만료일. 계정 정보는 출력하지 않는다."""
    from ohbuba.models import claude_cli

    used = provider == "claude-cli"
    state = claude_cli.status()
    if not state.installed:
        return Check(WARN if used else OK, "Claude", "claude 명령 없음" if used else "claude 명령 없음(쓰지 않음)",
                     claude_cli.INSTALL_HINT if used else "")
    info = f"{claude_cli.version()}, 로그인 방식 {state.method or '없음'}"
    if state.expiry_text():
        info += f", {state.expiry_text()}"
    if state.disconnected:
        info += ", 어부바에서 연결 해제됨"
    if used and (not state.usable or state.expiry_warning()):
        return Check(WARN, "Claude", info, claude_cli.login_command())
    return Check(OK, "Claude", info)


def windows_state_folder_check(os_name: str, state_dir: str, profile: str | None) -> Check | None:
    """Windows에서 상태 폴더(OHBUBA_HOME, 기본 ~/.ohbuba)가 사용자 프로필 폴더(USERPROFILE) 밖이면 경고한다(점검 A S7).
    auth.json 등은 POSIX 600 권한만 걸고 Windows에서는 프로필 폴더의 기본 권한에 기대기 때문이다.
    Windows 경로를 문자열로만 비교하므로(ntpath) 어느 OS에서도 시험할 수 있다. 다른 OS나 프로필을 모르면 None."""
    if os_name != "nt" or not profile:
        return None
    state = ntpath.normcase(ntpath.normpath(state_dir))
    home = ntpath.normcase(ntpath.normpath(profile)).rstrip("\\")
    if state == home or state.startswith(home + "\\"):
        return None
    return Check(WARN, "상태 폴더 위치", f"상태 폴더가 사용자 프로필 폴더 밖에 있습니다: {state_dir}",
                 "그 폴더의 auth.json(xAI 로그인 토큰)을 이 컴퓨터의 다른 계정이 읽을 수 있습니다. "
                 "OHBUBA_HOME을 사용자 프로필 폴더 안으로 옮기거나, 폴더 권한을 본인 계정만 읽게 바꾸세요")


def run_doctor(ctx: SetupContext) -> list[Check]:
    checks: list[Check] = []
    from ohbuba.config import ohbuba_home
    place = windows_state_folder_check(os.name, str(ohbuba_home()), os.environ.get("USERPROFILE"))
    if place is not None:
        checks.append(place)
    path = config_store.config_file(ctx.config_path)
    if path.is_file():
        text = path.read_text(encoding="utf-8", errors="replace")
        token, _ = ctx.secret_store().load(TELEGRAM_TOKEN)
        if redact(text) != text or (token and token in text):
            checks.append(Check(FAIL, "config.yaml 비밀", "비밀처럼 보이는 값이 들어 있습니다",
                                "토큰은 config.yaml에 쓰지 말고 ohbuba connect로 저장하세요"))
    try:
        config = ctx.config()
    except OhbubaError as exc:
        checks.append(Check(FAIL, "설정 검증", exc.format().splitlines()[0], "config.yaml을 고치세요"))
        return checks
    checks.append(Check(OK, "설정 검증", "형식과 범위가 맞음"))
    checks.append(_login_check(config.provider))
    checks.append(_claude_check(config.provider))
    checks += [Check(WARN, "설정 경고", w) for w in config.warnings]
    checks.append(_backup_cleanup_check(config))
    for setting in SETTINGS:
        if setting.check in CHECKS:
            checks += CHECKS[setting.check](ctx, config, setting, _get(config.raw, setting.path))
    from ohbuba.config import ohbuba_home
    from ohbuba.memory.doctor import memory_checks
    level = {"ok": OK, "warn": WARN, "fail": FAIL}
    for lv, name, msg, hint in memory_checks(ohbuba_home(), config.raw, rebuild=ctx.rebuild_index):
        checks.append(Check(level[lv], name, msg, hint))
    try:  # 예약(2B-5): 실행기 동작, 파일 형식, 실패가 많은 예약. 점검 자체가 실패해도 doctor는 계속
        from ohbuba.schedule.doctor import schedule_checks

        for lv, name, msg, hint in schedule_checks(ohbuba_home(), config.raw):
            checks.append(Check(level[lv], name, msg, hint))
    except Exception as exc:
        checks.append(Check(WARN, "예약 점검", f"점검하지 못했습니다({type(exc).__name__})"))
    for entry in CHANNEL_SETUPS.entries():
        checks += entry.obj.doctor(ctx, config)
    return checks


# ================================================================== 명령 등록부
@dataclass(frozen=True)
class LocalCommand:
    name: str
    help: str
    add_arguments: Callable[[argparse.ArgumentParser], None]
    run: Callable[[SetupContext, argparse.Namespace], int]
    remote: bool = False  # 원격 채널에서 부를 수 있는가(설정 명령은 모두 로컬 전용)


def _connect(ctx: SetupContext, args: argparse.Namespace) -> int:
    setup = _setup(ctx, args.channel)
    return setup.connect(ctx, args) if setup else 2


def _disconnect(ctx: SetupContext, args: argparse.Namespace) -> int:
    setup = _setup(ctx, args.channel)
    return setup.disconnect(ctx, args) if setup else 2


def _channels(ctx: SetupContext, args: argparse.Namespace) -> int:
    config = ctx.config()
    ctx.say("cli: 항상 사용")
    for entry in CHANNEL_SETUPS.entries():
        ctx.say(f"{entry.name}: {entry.obj.status(ctx, config)}")
    ctx.say("실행 중 연결 상태(끊김, 오류)는 ohbuba web 화면의 [상태]에서 봅니다.")
    return 0


def _doctor(ctx: SetupContext, args: argparse.Namespace) -> int:
    ctx.offline = bool(getattr(args, "offline", False))
    ctx.rebuild_index = bool(getattr(args, "rebuild_index", False))
    checks = run_doctor(ctx)
    for check in checks:
        line = f"[{check.level}] {check.name}: {check.message}"
        ctx.say(line + (f"\n        → {check.hint}" if check.hint else ""))
    failed = sum(1 for c in checks if c.level == FAIL)
    ctx.say(f"점검 {len(checks)}개, 실패 {failed}개")
    return 1 if failed else 0


def _telegram(ctx: SetupContext, args: argparse.Namespace) -> int:
    if args.action == "lock":
        telegram_lock.lock(ctx.config_path)
        ctx.say("Telegram을 잠갔습니다. 켜져 있는 ohbuba web에도 곧 적용됩니다. 풀기: ohbuba telegram unlock")
        return 0
    if args.action == "questions":
        return _set_questions(ctx)
    if args.action == "auto-password":
        return _auto_password(ctx, getattr(args, "sub", None))
    if not args.answer:
        telegram_lock.unlock(ctx.config_path)
        ctx.say(telegram_lock.TEXT[telegram_lock.OK])
        return 0
    answers = [ctx.getpass(f"{q} ") for q in telegram_lock.questions()] if telegram_lock.tries_left() else []
    result = telegram_lock.unlock_with_answers(answers, config_path=ctx.config_path)
    ctx.say(telegram_lock.TEXT[result])
    return 0 if result == telegram_lock.OK else 1


def _auto_password(ctx: SetupContext, sub: str | None) -> int:
    """텔레그램에서 자동 모드를 켤 때 받는 암호. 정하기·지우기는 이 컴퓨터에서만 된다."""
    if sub == "set":
        password = ctx.getpass("텔레그램 자동 모드 암호(화면에 보이지 않습니다): ")
        if not password:
            ctx.say("빈 암호는 정할 수 없습니다. 바꾼 것은 없습니다.")
            return 1
        if ctx.getpass("암호 다시: ") != password:
            ctx.say("두 번 입력이 다릅니다. 바꾼 것은 없습니다.")
            return 1
        telegram_auto_password.set_password(password, time.time())
        ctx.say("텔레그램 자동 모드 암호를 저장했습니다. 암호는 해시로만 남습니다.")
        return 0
    if sub == "clear":
        ctx.say("암호를 지웠습니다. 다시 정하기 전에는 텔레그램에서 자동 모드를 켤 수 없습니다."
                if telegram_auto_password.clear() else "정해 둔 암호가 없습니다.")
        return 0
    if sub == "status":
        if not telegram_auto_password.has_password():
            ctx.say("암호: 없음(텔레그램에서 자동 모드를 켤 수 없습니다)")
        else:
            left = telegram_auto_password.blocked_left(time.time())
            ctx.say("암호: 있음" + (f", 차단 중(약 {int(left // 60) + 1}분 남음)" if left > 0 else ""))
        return 0
    ctx.say("쓰는 법: ohbuba telegram auto-password set | clear | status")
    return 1


def _set_questions(ctx: SetupContext) -> int:
    ctx.say(f"본인 확인 질문을 정합니다(1~{telegram_lock.MAX_QUESTIONS}개, 있던 질문은 바뀝니다). "
            "질문을 비우고 Enter를 누르면 끝납니다.")
    pairs: list[tuple[str, str]] = []
    while len(pairs) < telegram_lock.MAX_QUESTIONS:
        question = ctx.ask(f"질문 {len(pairs) + 1}: ").strip()
        if not question:
            break
        answer = ctx.getpass("답(화면에 보이지 않습니다): ")
        if ctx.getpass("답 다시: ") != answer:
            ctx.say("두 답이 다릅니다. 이 질문을 다시 입력하세요.")
            continue
        pairs.append((question, answer))
    if not pairs:
        ctx.say("바꾼 것은 없습니다.")
        return 1
    try:
        telegram_lock.set_questions(pairs, config_path=ctx.config_path)
    except ValueError as exc:
        ctx.say(str(exc))
        return 1
    ctx.say(f"질문 {len(pairs)}개를 저장했습니다. 답은 해시로만 남습니다.")
    return 0


def _telegram_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=("lock", "unlock", "questions", "auto-password"),
                        help="잠그기, 풀기, 본인 확인 질문 정하기, 자동 모드 암호(auto-password set|clear|status)")
    parser.add_argument("sub", nargs="?", choices=("set", "clear", "status"), help="auto-password: 정하기, 지우기, 상태")
    parser.add_argument("--answer", action="store_true", help="unlock: 본인 확인 질문에 답해 풀기")


def _channel_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("channel", help="채널 이름(" + ", ".join(CHANNEL_SETUPS.names()) + ")")


def _connect_args(parser: argparse.ArgumentParser) -> None:
    _channel_arg(parser)
    parser.add_argument("--new-token", action="store_true", help="Telegram: 저장된 토큰 대신 새 토큰을 입력")
    parser.add_argument("--pair", action="store_true", help="Telegram: 이미 연결돼 있어도 기기를 새로 연결")


def _disconnect_args(parser: argparse.ArgumentParser) -> None:
    _channel_arg(parser)
    parser.add_argument("--yes", action="store_true", help="확인 질문 없이 끊기")


def _doctor_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--rebuild-index", action="store_true", help="세션 색인이 어긋났으면 기록에서 다시 만듦")
    parser.add_argument("--offline", action="store_true", help="Telegram 서버에 묻는 점검(토큰 유효, 폴링)을 건너뜀")


LOCAL_COMMANDS = Registry("command")
for _command in (
    LocalCommand("connect", "채널 연결(web, telegram)", _connect_args, _connect),
    LocalCommand("channels", "채널 연결 상태 보기", lambda p: None, _channels),
    LocalCommand("disconnect", "채널 연결 끊기(Telegram은 허용 목록과 토큰 삭제)", _disconnect_args, _disconnect),
    LocalCommand("doctor", "설정과 채널 점검", _doctor_args, _doctor),
    LocalCommand("telegram", "Telegram 잠금과 본인 확인 질문", _telegram_args, _telegram),
):
    LOCAL_COMMANDS.register(_command.name, _command, security=LOCAL_SECURITY)


def run_local_command(name: str, args: argparse.Namespace, ctx: SetupContext) -> int:
    entry = LOCAL_COMMANDS.get(name)
    if entry is None:
        return 2
    try:
        return entry.obj.run(ctx, args)
    except OhbubaError as exc:
        ctx.say(exc.format())
        return 2
    except KeyboardInterrupt:
        ctx.say("\n그만뒀습니다.")
        return 130


__all__ = ["CHANNEL_SETUPS", "CHECKS", "LOCAL_COMMANDS", "Check", "SetupContext", "connect_flow", "print_qr", "run_doctor",
           "run_local_command"]
