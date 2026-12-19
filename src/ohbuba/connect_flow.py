"""웹 설정과 CLI가 같이 부르는 비대화형 연결 절차.

토큰 원문, 세션 쿠키, CSRF 값은 반환 값·예외·로그에 넣지 않는다.
저장돼 있으면 앞 4글자(mask)만 보여 준다. 페어링은 블로킹하지 않고 상태 조회로 확인한다.
"""

from __future__ import annotations

import socket
from dataclasses import asdict, dataclass
from typing import Any

from ohbuba.clock import Clock, SystemClock
from ohbuba.config import Config
from ohbuba.config_schema import BY_PATH
from ohbuba.errors import ConfigError, OhbubaError
from ohbuba.gateway.telegram import Pairing, TelegramAdapter, TelegramError, deep_link
from ohbuba.gateway.telegram.api import BOT_IN_USE_TEXT
from ohbuba.safety.secrets import redact
from ohbuba.secret_store import TELEGRAM_TOKEN, SecretStore, mask
from ohbuba.setup_commands import CHANNEL_SETUPS, Check, SetupContext, run_doctor

CONNECTED = "연결됨"
NEEDS_SETUP = "설정 필요"
ERROR = "오류"
RESTART_UNAVAILABLE = "이 실행은 스스로 다시 켤 수 없습니다"
LOCAL_ONLY = "이 컴퓨터에서만 입력할 수 있고, 저장 후에는 다시 볼 수 없습니다."
LAN_DENIED = "같은 와이파이 접속이 켜져 있는 동안에는 막아 둡니다. 바꾸려면 먼저 '같은 와이파이에서 접속'을 끄세요."
APPLY_NOW = "재시작 없이 적용됐습니다."  # 실행 중인 어댑터에서 확인했을 때만 쓴다(Rev 2.2 V2)
NEEDS_RESTART = "저장됨, 재시작 후 적용. 재시작이 필요합니다."


class ConnectError(OhbubaError):
    """연결 절차가 거부한 요청. 메시지에 비밀 값을 넣지 않는다."""


@dataclass
class FlowResult:
    ok: bool
    message: str
    data: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        body = {"ok": self.ok, "message": self.message, **self.data}
        return body


def _safe(text: str) -> str:
    return redact(text or "")


def _reason_for_token(exc: TelegramError) -> str:
    """토큰 검증 실패를 쉬운 한국어로. 토큰 원문과 API 설명은 넣지 않는다."""
    if exc.code in (401, 404):
        return "토큰이 올바르지 않습니다(Telegram이 거부함). BotFather에서 토큰을 다시 확인하세요."
    if exc.code == 0:
        return "인터넷에서 Telegram에 닿지 않습니다. 네트워크(프록시, 방화벽)를 확인한 뒤 다시 시도하세요."
    if exc.code == 409:
        return BOT_IN_USE_TEXT
    return "봇 토큰을 확인하지 못했습니다. 잠시 뒤 다시 시도하세요."


class _NullInbox:
    session_id = ""

    def submit(self, event: Any) -> str:
        return "ignored"


class ConnectFlow:
    """채널 카드, 토큰 저장, 페어링, 허용 사용자, 웹 접속, 점검, 재시작 요청."""

    def __init__(self, ctx: SetupContext | None = None, *, clock: Clock | None = None,
                 config_path: Any = None, store: SecretStore | None = None) -> None:
        self.ctx = ctx or SetupContext(
            out=_Sink(), inp=_Sink(), config_path=config_path, store=store,
            clock=clock or SystemClock(),
        )
        self.clock = self.ctx.clock
        self._pairing: Pairing | None = None
        self._adapter: TelegramAdapter | None = None
        self._code: str | None = None
        self._link: str | None = None
        self._bot_name: str | None = None
        self._names: dict[str, str] = {}  # 사용자 ID → 표시 이름(메모리, config에는 ID만)
        self._paired_now: list[str] = []
        self.on_change: Any = None  # 실행 중 Telegram 어댑터에 변경을 알린다(U1)

    def _changed(self, what: str) -> Any:
        """실행 중인 Telegram에 알리고, 알린 뒤의 실제 상태를 돌려준다(없거나 실패하면 None)."""
        if self.on_change is not None:
            try:
                return self.on_change(what)
            except Exception:
                return None
        return None

    @staticmethod
    def _verified(state: Any, *, want_running: bool) -> bool:
        """알린 뒤의 상태가 기대와 맞는가. 확인할 수 없으면 False(=재시작 후 적용이라고 말한다)."""
        if not isinstance(state, dict) or "running" not in state:
            return False
        if want_running:
            return bool(state.get("running")) and state.get("label") == "On"
        return not state.get("running")

    def _apply_note(self, state: Any, *, want_running: bool) -> tuple[str, dict[str, Any]]:
        ok = self._verified(state, want_running=want_running)
        return (APPLY_NOW if ok else NEEDS_RESTART), {"applied": ok, "restart": not ok}

    def telegram_state(self, runtime: Any) -> FlowResult:
        state = runtime.state() if runtime is not None else {}
        return FlowResult(True, str(state.get("reason") or ""), {"telegram": state, "applied": True})

    def cards(self) -> FlowResult:
        config = self._config()
        items = []
        for entry in CHANNEL_SETUPS.entries():
            items.append(self._card(entry.name, entry.obj, config))
        return FlowResult(True, "", {"channels": items})

    def _card(self, name: str, setup: Any, config: Config) -> dict[str, Any]:
        line = setup.status(self.ctx, config)
        if name == "telegram":
            return self._telegram_card(line, config)
        return self._web_card(line, config)

    def _telegram_card(self, line: str, config: Config) -> dict[str, Any]:
        tg = config.raw["channels"]["telegram"]
        token, _where = self.ctx.secret_store().load(TELEGRAM_TOKEN)
        users = [str(u) for u in tg.get("allowed_user_ids") or []]
        shown = mask(token) if token else None
        if not token or (tg.get("enabled") and not users):
            state, action = NEEDS_SETUP, "connect"
            reason = "봇 토큰을 넣고 폰에서 연결하세요." if not token else "아직 허용된 사용자가 없습니다."
        elif "오류" in line or (tg.get("enabled") and not token):
            state, action, reason = ERROR, "connect", line
        elif tg.get("enabled") and users:
            state, action = CONNECTED, "disconnect"
            reason = f"허용 사용자 {len(users)}명"
            if tg.get("locked"):
                reason = "잠금 중. 이 컴퓨터에서 다시 연결하면 풀립니다."
        else:
            state, action, reason = NEEDS_SETUP, "connect", "꺼져 있습니다."
        return {
            "name": "telegram", "title": "Telegram", "state": state, "reason": _safe(reason),
            "action": action, "token_hint": shown, "enabled": bool(tg.get("enabled")),
            "users": [{"id": uid, "name": self._names.get(uid) or uid} for uid in users],
            "bot_name": self._bot_name, "hint": LOCAL_ONLY,
        }

    def _web_card(self, line: str, config: Config) -> dict[str, Any]:
        web = config.raw["channels"]["web"]
        enabled = bool(web.get("enabled"))
        lan = bool(web.get("lan"))
        if not enabled:
            state, action, reason = NEEDS_SETUP, "enable", "웹 화면이 꺼져 있습니다."
        else:
            state, action = CONNECTED, "disconnect"
            mode = "같은 와이파이" if lan else "이 컴퓨터에서만"
            reason = f"{web.get('host')}:{web.get('port')}, {mode}"
        return {
            "name": "web", "title": "웹 화면", "state": state, "reason": _safe(reason),
            "action": action, "enabled": enabled, "lan": lan, "port": int(web.get("port") or 8765),
            "host": str(web.get("host") or "127.0.0.1"),
        }

    def verify_token(self, token: str) -> FlowResult:
        """BotApi.getMe로 확인하고 저장한다. 응답에는 봇 이름만 넣고 토큰은 넣지 않는다."""
        raw = (token or "").strip()
        if not raw:
            raise ConnectError("토큰이 비어 있습니다.", "봇 토큰을 입력하세요.", "BotFather가 준 토큰을 붙여넣으세요.")
        api = self.ctx.api(raw)
        try:
            me = api.call("getMe") or {}
        except TelegramError as exc:
            raise ConnectError(_reason_for_token(exc), "토큰을 저장하지 않았습니다.",
                               "BotFather에서 토큰을 확인하세요.") from None
        username = str(me.get("username") or "").strip()
        if not username:
            raise ConnectError("봇 이름을 확인하지 못했습니다.", "토큰을 저장하지 않았습니다.",
                               "BotFather에서 봇을 다시 확인하세요.")
        self.ctx.secret_store().save(TELEGRAM_TOKEN, raw)
        self._bot_name = username
        self._drop_pairing()
        state = self._changed("token")
        tg = self._config().raw["channels"]["telegram"]
        message, data = f"봇 @{username}을 확인했습니다. 저장했습니다.", {"applied": False, "restart": False}
        if tg.get("enabled") and tg.get("allowed_user_ids"):  # 이미 연결된 봇의 토큰을 바꿈: 실제로 다시 켜졌는지 본다
            note, data = self._apply_note(state, want_running=True)
            message += " " + note
        return FlowResult(True, message, {"bot_name": username, "token_hint": mask(raw), **data})

    def start_pairing(self) -> FlowResult:
        """코드를 만들고 바로 반환한다. 폰이 열 때까지 기다리지 않는다."""
        token, _where = self.ctx.secret_store().load(TELEGRAM_TOKEN)
        if not token:
            raise ConnectError("저장된 봇 토큰이 없습니다.", "먼저 토큰을 저장하세요.", "1단계에서 토큰을 입력하세요.")
        config = self._config()
        api = self.ctx.api(token)
        try:
            me = api.call("getMe") or {}
        except TelegramError as exc:
            raise ConnectError(_reason_for_token(exc), "페어링을 시작하지 않았습니다.",
                               "토큰을 다시 저장하세요.") from None
        username = str(me.get("username") or "").strip()
        if not username:
            raise ConnectError("봇 이름을 확인하지 못했습니다.", "페어링을 시작하지 않았습니다.",
                               "토큰을 다시 저장하세요.")
        self._bot_name = username
        p = config.raw["pairing"]
        pairing = Pairing(self.clock, digits=int(p["code_digits"]), ttl_min=float(p["code_ttl_min"]),
                          max_attempts=int(p["max_attempts"]))
        allowed = [str(u) for u in config.raw["channels"]["telegram"].get("allowed_user_ids") or []]
        adapter = TelegramAdapter(api, clock=self.clock, allowed_user_ids=allowed, pairing=pairing,
                                  poll_timeout=0, on_paired=self._note_paired)
        adapter.bind(_NullInbox())
        self._changed("pairing_start")
        try:
            adapter.prepare()
        except TelegramError as exc:
            self._changed("pairing_end")
            raise ConnectError(_reason_for_token(exc), "페어링을 시작하지 않았습니다.",
                               "네트워크를 확인하세요.") from None
        code = pairing.new_code()
        link = deep_link(username, code)
        self._pairing = pairing
        self._adapter = adapter
        self._code = code
        self._link = link
        return FlowResult(True, "폰에서 링크를 열고 [시작]을 누르세요.", self._pairing_view(paired=False))

    def poll_pairing(self) -> FlowResult:
        """한 번만 업데이트를 보고, 남은 시간과 연결 여부를 돌려준다."""
        adapter, pairing = self._adapter, self._pairing
        if adapter is None or pairing is None or not self._code:
            return FlowResult(True, "진행 중인 연결 코드가 없습니다.", {
                "active": False, "paired": False, "discarded": True,
            })
        if pairing._code is not None and not pairing.active:
            self._drop_pairing()
            return FlowResult(True, "연결 코드가 만료되었거나 실패 횟수를 넘겨 폐기했습니다.", {
                "active": False, "paired": False, "discarded": True,
            })
        before = set(adapter.allowed_user_ids)
        self._paired_now = []
        try:
            adapter.poll_once()
        except TelegramError as exc:
            self._drop_pairing()
            raise ConnectError(_reason_for_token(exc), "연결 코드를 폐기했습니다.",
                               "다시 페어링을 시작하세요.") from None
        added = list(self._paired_now) or [uid for uid in adapter.allowed_user_ids if uid not in before]
        if added:
            self._capture_names(adapter)
            self._remember_names(added)
            users = adapter.allowed_user_ids
            self.ctx.update({
                "channels.telegram.enabled": True,
                "channels.telegram.allowed_user_ids": users,
                "channels.telegram.locked": False,
            })
            self._pairing_done = True
            self._drop_pairing()
            self._pairing_done = False
            note, applied = self._apply_note(self._changed("pairing_end"), want_running=True)
            return FlowResult(True, "연결됨. " + note + " 봇에게 메시지를 보내 보세요.", {
                "active": False, "paired": True, **applied,
                "users": [{"id": uid, "name": self._names.get(uid) or uid} for uid in users],
            })
        self._expire_if_needed()
        if self._pairing is None:
            return FlowResult(True, "연결 코드가 만료되었거나 실패 횟수를 넘겨 폐기했습니다.", {
                "active": False, "paired": False, "discarded": True,
            })
        return FlowResult(True, "아직 연결되지 않았습니다.", self._pairing_view(paired=False))

    def note_display_name(self, user_id: str, name: str | None) -> None:
        if user_id and name:
            self._names[str(user_id)] = str(name)

    def remove_user(self, user_id: str) -> FlowResult:
        uid = str(user_id or "").strip()
        if not uid:
            raise ConnectError("사용자를 지정하세요.", "지운 사용자는 없습니다.", "목록에서 한 명을 고르세요.")
        config = self._config()
        users = [str(u) for u in config.raw["channels"]["telegram"].get("allowed_user_ids") or []]
        if uid not in users:
            raise ConnectError("그 사용자는 허용 목록에 없습니다.", "바꾼 것은 없습니다.", "목록을 다시 불러오세요.")
        users = [u for u in users if u != uid]
        self._names.pop(uid, None)
        changes: dict[str, Any] = {"channels.telegram.allowed_user_ids": users}
        if not users:
            changes["channels.telegram.enabled"] = False
        self.ctx.update(changes)
        note, applied = self._apply_note(self._changed("users"), want_running=bool(users))
        return FlowResult(True, note, {
            **applied,
            "users": [{"id": u, "name": self._names.get(u) or u} for u in users],
        })

    def disconnect(self, channel: str, *, confirm: bool) -> FlowResult:
        if not confirm:
            raise ConnectError("연결 해제를 확인하지 않았습니다.", "바꾼 것은 없습니다.", "확인 후 다시 요청하세요.")
        name = str(channel or "").strip()
        if name == "telegram":
            self.ctx.secret_store().delete(TELEGRAM_TOKEN)
            self.ctx.update({
                "channels.telegram.enabled": False,
                "channels.telegram.allowed_user_ids": [],
                "channels.telegram.locked": False,
            })
            self._names.clear()
            self._bot_name = None
            self._drop_pairing()
            note, applied = self._apply_note(self._changed("disconnect"), want_running=False)
            return FlowResult(True, "Telegram 연결을 끊었습니다. " + note, {**applied, "channel": "telegram"})
        if name == "web":
            # 지금 이 화면을 보내는 서버가 꺼지는 설정이라 실행 중에는 끄지 않는다(끄면 응답과 화면이 끊긴다).
            self.ctx.update({"channels.web.enabled": False, "channels.web.lan": False})
            return FlowResult(True, "웹 화면 끄기를 저장했습니다. " + NEEDS_RESTART, {
                "applied": False, "restart": True, "channel": "web",
            })
        raise ConnectError("알 수 없는 채널입니다.", "바꾼 것은 없습니다.", "web 또는 telegram을 지정하세요.")

    def set_web(self, *, lan: bool | None = None, port: int | None = None) -> FlowResult:
        """포트와 LAN은 설정만 저장한다. 다른 프로세스는 건드리지 않는다."""
        changes: dict[str, Any] = {}
        restart = False
        data: dict[str, Any] = {"applied": False, "restart": False}
        if lan is not None:
            changes["channels.web.lan"] = bool(lan)
            changes["channels.web.enabled"] = True
            restart = True
            if lan:
                data["addresses"] = self._lan_addresses()
                data["qr_text"] = "\n".join(data["addresses"])
        if port is not None:
            self._check_port(int(port))
            changes["channels.web.port"] = int(port)
            restart = True
        if not changes:
            raise ConnectError("바꿀 항목이 없습니다.", "저장하지 않았습니다.", "LAN 또는 포트를 지정하세요.")
        self.ctx.update(changes)
        data["restart"] = restart
        data["applied"] = False
        message = NEEDS_RESTART if restart else APPLY_NOW
        if lan:
            message = "같은 와이파이 접속을 켰습니다. " + message
        elif lan is False:
            message = "같은 와이파이 접속을 껐습니다. " + message
        return FlowResult(True, message, data)

    def doctor(self) -> FlowResult:
        checks = []
        for check in run_doctor(self.ctx):
            checks.append({
                "name": check.name,
                "level": check.level,
                "message": _safe(check.message),
                "hint": _safe(check.hint),
            })
        failed = sum(1 for c in checks if c["level"] == "실패")
        return FlowResult(failed == 0, f"점검 {len(checks)}개, 실패 {failed}개", {"checks": checks})

    def restart(self) -> FlowResult:
        """M1이 제공할 ohbuba.restart.request_restart만 호출한다. 없으면 안내만 돌려준다."""
        try:
            from ohbuba.restart import request_restart
        except ImportError:
            return FlowResult(False, RESTART_UNAVAILABLE, {"mode": None, "restarted": False})
        try:
            result = request_restart()
        except Exception:
            return FlowResult(False, RESTART_UNAVAILABLE, {"mode": None, "restarted": False})
        ok = bool(getattr(result, "ok", False))
        message = _safe(str(getattr(result, "message", "") or ""))
        if not message:
            message = "다시 켰습니다." if ok else RESTART_UNAVAILABLE
        return FlowResult(ok, message, {
            "mode": getattr(result, "mode", None),
            "restarted": ok,
        })

    def lan_locked(self) -> bool:
        """서버가 LAN으로 떠 있거나 설정에서 같은 와이파이를 허용하면 민감한 변경을 막는다."""
        try:
            return bool(self._config().raw["channels"]["web"].get("lan"))
        except OhbubaError:
            return False

    # ------------------------------------------------------------------ 내부
    def _config(self) -> Config:
        return self.ctx.config()

    def _check_port(self, port: int) -> None:
        setting = BY_PATH["channels.web.port"]
        if setting.min is not None and port < setting.min or setting.max is not None and port > setting.max:
            raise ConnectError("포트가 허용 범위를 벗어났습니다.", "저장하지 않았습니다.",
                               f"{int(setting.min)}부터 {int(setting.max)} 사이만 쓸 수 있습니다.")

    def _lan_addresses(self) -> list[str]:
        from ohbuba.gateway.web.server import lan_addresses

        port = int(self._config().raw["channels"]["web"].get("port") or 8765)
        found = lan_addresses()
        if not found:
            found = [_guess_lan_ip()]
        return [f"http://{ip}:{port}/" for ip in found if ip]

    def _pairing_view(self, *, paired: bool) -> dict[str, Any]:
        pairing = self._pairing
        now = self.clock.time()
        expires = pairing.expires_at if pairing else None
        remaining = max(0, int(expires - now)) if expires else 0
        attempts_left = None
        if pairing is not None:
            attempts_left = max(0, pairing.max_attempts - pairing._attempts)
        return {
            "active": bool(pairing and pairing.active and self._code),
            "paired": paired,
            "code": self._code if pairing and pairing.active else None,
            "link": self._link if pairing and pairing.active else None,
            "expires_at": expires if pairing and self._code else None,
            "remaining_sec": remaining if pairing and pairing.active else 0,
            "attempts_left": attempts_left,
            "bot_name": self._bot_name,
            "applied": False,
            "restart": False,
        }

    def _expire_if_needed(self) -> None:
        pairing = self._pairing
        if pairing is None:
            return
        if pairing._code is not None and not pairing.active:
            pairing.discard()
        if not pairing.active:
            self._drop_pairing()

    def _drop_pairing(self) -> None:
        if self._pairing is not None:
            self._pairing.discard()
            was_active = True
        else:
            was_active = False
        self._pairing = None
        self._adapter = None
        self._code = None
        self._link = None
        if was_active and not getattr(self, "_pairing_done", False):
            self._changed("pairing_end")

    def _note_paired(self, user_id: str) -> None:
        self._paired_now.append(str(user_id))

    def _capture_names(self, adapter: TelegramAdapter) -> None:
        """어댑터가 이미 받은 업데이트에서 표시 이름만 기억한다. 토큰은 읽지 않는다."""
        seen = getattr(adapter, "_last_users", None)
        if isinstance(seen, dict):
            for uid, name in seen.items():
                if name:
                    self._names[str(uid)] = str(name)

    def _remember_names(self, user_ids: list[str]) -> None:
        for uid in user_ids:
            self._names.setdefault(uid, uid)


def check_to_dict(check: Check) -> dict[str, str]:
    data = asdict(check)
    return {k: _safe(str(v)) for k, v in data.items()}


def _guess_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            return sock.getsockname()[0]
    except OSError:
        return ""


class _Sink:
    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        return None

    def readline(self) -> str:
        return ""


def guard_config(update) -> Any:
    """ctx.update가 ConfigError를 ConnectError로 바꾸게 감싼다(비밀은 메시지에 없음)."""
    def wrapped(changes: dict[str, Any]) -> None:
        try:
            update(changes)
        except ConfigError as exc:
            raise ConnectError(_safe(exc.format().splitlines()[0]), "저장하지 않았습니다.",
                               "값을 확인하세요.") from None
    return wrapped
