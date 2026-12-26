
"""실행 중인 웹 서버에서 Telegram 어댑터를 켜고 끄고 다시 읽는다(사용성 U1).

웹 설정 화면에서 토큰을 저장하거나 페어링이 끝나면 다시 켜지 않아도 Telegram이 동작하게 한다.
페어링 중에는 같은 봇을 두 곳에서 폴링하지 않도록 실행 중 어댑터를 잠시 멈춘다.
오류는 쉬운 한국어 문구로만 남기고 토큰은 넣지 않는다.
"""

from __future__ import annotations

import io
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ohbuba import config_store, telegram_identity
from ohbuba.config import load_config
from ohbuba.gateway.telegram import BotApi, TelegramError
from ohbuba.gateway.telegram.api import API_BASE, BOT_IN_USE_TEXT
from ohbuba.secret_store import LABELS, TELEGRAM_TOKEN, SecretStore

OFF, READY, ON = "Off", "Ready", "On"


def explain(exc: TelegramError) -> str:
    """Telegram 오류를 쉬운 한국어로. 토큰과 API 설명 원문은 넣지 않는다."""
    if exc.code in (401, 404):
        return "토큰이 올바르지 않습니다(Telegram이 거부함). 토큰을 다시 입력하세요."
    if exc.code == 409:
        return BOT_IN_USE_TEXT
    if exc.code == 0:
        return "인터넷에서 Telegram에 닿지 않습니다. 네트워크(프록시, 방화벽)를 확인하세요."
    return "Telegram이 요청을 처리하지 못했습니다(오류 " + str(exc.code) + "). 잠시 뒤 다시 시도하세요."


class TelegramRuntime:
    def __init__(self, gateway: Any, *, config_path: Path | None = None, store: SecretStore | None = None,
                 api_factory: Callable[[str], BotApi] | None = None, err: Any = None) -> None:
        self.gateway = gateway
        self.config_path = config_path
        self.store = store
        self.api_factory = api_factory
        self.err = err
        self.adapter: Any = None
        self.token: str | None = None
        self.paused_for_pairing = False
        self.last_error: str | None = None
        self._lock = threading.RLock()

    def _store(self) -> SecretStore:
        return self.store or SecretStore()

    def _api(self, token: str) -> BotApi:
        if self.api_factory is not None:
            return self.api_factory(token)
        base = os.environ.get("OHBUBA_TELEGRAM_API_BASE") or API_BASE  # 시험용 가짜 서버 주소
        return BotApi(token, base_url=base, timeout=40)

    def attach_initial(self, adapter: Any, token: str | None) -> None:
        """시작할 때 run_web이 이미 붙인 어댑터를 기억한다."""
        self.adapter, self.token = adapter, token

    def _stop_adapter(self) -> None:
        if self.adapter is None:
            return
        self.gateway.close_phone_window("텔레그램 연결 끊김")
        try:
            self.adapter.stop()
        except Exception:
            pass
        self.gateway.channels.unregister("telegram")
        self.gateway._adapters.pop("telegram", None)
        self.gateway.status.pop("telegram", None)
        self.adapter = None
        self.token = None

    def sync(self) -> dict[str, Any]:
        """설정과 저장된 토큰에 맞춰 어댑터를 켜거나 끄거나 새 토큰으로 다시 켠다."""
        from ohbuba.channel_commands import attach_telegram

        with self._lock:
            try:
                config = load_config(self.config_path)
            except Exception:
                self.last_error = "설정 파일을 읽을 수 없습니다."
                return self.state()
            tg = config.raw["channels"]["telegram"]
            token, _ = self._store().load(TELEGRAM_TOKEN)
            if self.adapter is not None and token and token != self.token:
                self.gateway.close_phone_window("봇 토큰 변경")
            wanted = bool(tg.get("enabled")) and bool(token) and bool(tg.get("allowed_user_ids"))
            if self.paused_for_pairing:
                return self.state()
            if not wanted:
                self._stop_adapter()
                return self.state()
            if self.adapter is not None and token == self.token:
                self.adapter.locked = bool(tg.get("locked"))
                allowed = {str(u) for u in tg.get("allowed_user_ids") or []}
                self.adapter._allowed = allowed
                self.gateway.set_allowed_users("telegram", allowed)
                return self.state()
            self._stop_adapter()
            adapter = attach_telegram(config, self.gateway, self.err or io.StringIO(), config_path=self.config_path,
                                      store=self.store, api_factory=self._api)
            if adapter is None:
                return self.state()
            self.adapter, self.token = adapter, token
            self.gateway._safe("telegram", lambda: adapter.start(self.gateway))
            if self.gateway.status.get("telegram") == "error":
                self.last_error = self._probe(token or "") or "Telegram을 켜지 못했습니다."
            else:
                self.last_error = None
            return self.state()

    def _probe(self, token: str) -> str | None:
        try:
            self._api(token).call("getMe")
        except TelegramError as exc:
            return explain(exc)
        except Exception:
            return "Telegram에 연결하지 못했습니다."
        return None

    def pause_for_pairing(self) -> None:
        with self._lock:
            if self.adapter is not None:
                self._stop_adapter()
            self.paused_for_pairing = True

    def resume_after_pairing(self) -> dict[str, Any]:
        with self._lock:
            self.paused_for_pairing = False
        return self.sync()

    def stop(self) -> None:
        with self._lock:
            self._stop_adapter()

    def state(self) -> dict[str, Any]:
        """설정 화면이 쓰는 Telegram 상태(On/Ready/Off, 단계, 이유, 다음에 할 일)."""
        try:
            config = load_config(self.config_path)
        except Exception:
            return {"label": OFF, "step": 1, "reason": "설정 파일을 읽을 수 없습니다.", "next": ""}
        tg = config.raw["channels"]["telegram"]
        token, where = self._store().load(TELEGRAM_TOKEN)
        users = [str(u) for u in tg.get("allowed_user_ids") or []]
        base = {"has_token": bool(token), "users": len(users), "locked": bool(tg.get("locked")),
                "store": LABELS.get(where or "", None)}
        if not token:
            return {**base, "label": OFF, "step": 1, "reason": "봇 토큰이 아직 없습니다.",
                    "next": "BotFather에서 받은 봇 토큰을 입력하세요."}
        if tg.get("locked"):
            return {**base, "label": OFF, "step": 3, "reason": "잠금 중입니다.",
                    "next": "[잠금 풀기]를 누르면 다시 쓸 수 있습니다."}
        if not users:
            return {**base, "label": READY, "step": 3, "reason": "봇은 확인됐지만 아직 페어링 전입니다.",
                    "next": "폰에서 링크를 열고 [시작]을 누르거나, 봇에게 코드를 담아 /start 를 보내 주세요."}
        if not tg.get("enabled"):
            return {**base, "label": OFF, "step": 3, "reason": "Telegram 연결이 꺼져 있습니다.",
                    "next": "[다시 연결]을 누르세요."}
        if self.paused_for_pairing:
            return {**base, "label": READY, "step": 3, "reason": "새 기기를 연결하는 중입니다.",
                    "next": "폰에서 [시작]을 누르세요."}
        runtime = getattr(self.adapter, "status", "stopped") if self.adapter is not None else "stopped"
        if self.adapter is None or runtime == "stopped":
            return {**base, "label": READY, "step": 3, "reason": "연결은 저장됐지만 지금 받는 중이 아닙니다.",
                    "next": "[다시 연결]을 누르세요."}
        if runtime != "connected":
            status = getattr(self.adapter, "status", "")
            reason = self.last_error or ("토큰이 올바르지 않습니다(Telegram이 거부함)." if status == "token_invalid"
                                         else "Telegram에 연결하지 못하고 있습니다. 네트워크를 확인하세요.")
            return {**base, "label": OFF, "step": 3, "reason": reason,
                    "next": "원인을 고친 뒤 [다시 연결]을 누르세요."}
        return {**base, "label": ON, "step": 3, "reason": "연결됨. 봇에게 메시지를 보내 보세요.",
                "next": "봇에게 메시지를 보내 보세요."}


def unlock(config_path: Path | None = None) -> None:
    telegram_identity.set_lock("")
    config_store.update({"channels.telegram.locked": False}, path=config_path)

