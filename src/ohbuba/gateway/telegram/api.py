"""Telegram Bot API 호출. 토큰은 요청 주소에만 쓰고 오류 문구, repr, 기록에는 남기지 않는다.

한도 값은 공식 문서에서 확인했다(Bot API 10.5, https://core.telegram.org/bots/api, 2026-12-14 확인):
- sendMessage의 text: "1-4096 characters after entities parsing"
- InlineKeyboardButton.callback_data: "1-64 bytes"
- getFile: "The maximum file size to download is 20 MB"
- 같은 채팅에 초당 1개를 넘기지 말 것, 넘기면 429(https://core.telegram.org/bots/faq). 429에는 retry_after가 온다.
"""

from __future__ import annotations

import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from ohbuba.clock import Clock, SystemClock
from ohbuba.safety.secrets import add_known, redact

API_BASE = "https://api.telegram.org"
MESSAGE_MAX_CHARS = 4096
CALLBACK_DATA_MAX_BYTES = 64
FILE_DOWNLOAD_MAX_BYTES = 20 * 1024 * 1024
MIN_SEND_INTERVAL_SEC = 1.0
BOT_IN_USE_TEXT = "다른 곳에서 같은 봇을 이미 쓰고 있습니다. 그 프로그램을 끈 뒤 다시 시도하세요."  # 409(점검 A 낮음 7-21)
# 채팅에 메시지를 만들거나 바꾸는 호출만 속도 제한을 받는다(입력 중 표시, 버튼 응답은 메시지가 아니다)
_RATE_LIMITED = frozenset({"sendMessage", "editMessageText"})


class TelegramError(Exception):
    """Bot API 오류. 문구에는 오류 번호와 가린 설명만 든다(주소와 토큰은 넣지 않는다)."""

    def __init__(self, code: int, description: str = "", retry_after: float | None = None) -> None:
        self.code = code
        self.description = redact(description)
        self.retry_after = retry_after
        super().__init__(f"Telegram API 오류 {code}: {self.description}")


class FileTooLarge(TelegramError):
    def __init__(self, size: int, limit: int) -> None:
        super().__init__(413, f"파일이 너무 큼({size}바이트, 한도 {limit}바이트)")


class BotApi:
    def __init__(self, token: str, *, base_url: str = API_BASE, timeout: float = 10.0,
                 client: httpx.Client | None = None, clock: Clock | None = None,
                 sleep: Callable[[float], None] = time.sleep, min_interval_sec: float = MIN_SEND_INTERVAL_SEC,
                 max_retries: int = 2) -> None:
        if not token:
            raise ValueError("봇 토큰이 비어 있습니다")
        add_known(token)  # 어디선가 토큰이 문장에 섞여도 가려지게 한다
        self._token = token
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._client = client or httpx.Client(timeout=timeout)
        self._clock = clock or SystemClock()
        self._sleep = sleep
        self._interval = min_interval_sec
        self._max_retries = max_retries
        self._last_send: dict[Any, float] = {}
        self._rate_lock = threading.Lock()

    def __repr__(self) -> str:
        return "BotApi(token=[비밀])"

    def close(self) -> None:
        self._client.close()

    def call(self, method: str, params: dict[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        """한 번 호출한다. 속도 제한과 재시도는 하지 않는다(send가 한다)."""
        url = f"{self._base}/bot{self._token}/{method}"
        try:
            resp = self._client.post(url, json=params or {}, timeout=timeout or self._timeout)
        except httpx.HTTPError as exc:
            raise TelegramError(0, f"연결 실패({type(exc).__name__})") from None  # 원래 예외에는 주소가 들어 있다
        return self._result(resp)

    def send_document(self, chat_id: int, filename: str, data: bytes) -> Any:
        """파일 하나를 채팅에 보낸다(multipart)."""
        self._wait_turn(chat_id)
        try:
            resp = self._client.post(f"{self._base}/bot{self._token}/sendDocument", data={"chat_id": str(chat_id)},
                                     files={"document": (filename, data)}, timeout=self._timeout)
        except httpx.HTTPError as exc:
            raise TelegramError(0, f"연결 실패({type(exc).__name__})") from None
        return self._result(resp)

    def _result(self, resp: httpx.Response) -> Any:
        try:
            data = resp.json()
        except ValueError:
            raise TelegramError(resp.status_code, "응답이 JSON이 아님") from None
        if not isinstance(data, dict) or not data.get("ok"):
            data = data if isinstance(data, dict) else {}
            extra = data.get("parameters") if isinstance(data.get("parameters"), dict) else {}
            retry = extra.get("retry_after")
            raise TelegramError(int(data.get("error_code") or resp.status_code), str(data.get("description", "")),
                                float(retry) if isinstance(retry, (int, float)) else None)
        return data.get("result")

    def send(self, method: str, params: dict[str, Any]) -> Any:
        """채팅으로 나가는 호출. 같은 채팅에는 간격을 두고, 429면 알려 준 시간만큼 기다렸다 다시 보낸다."""
        for attempt in range(self._max_retries + 1):
            if method in _RATE_LIMITED:
                self._wait_turn(params.get("chat_id"))
            try:
                return self.call(method, params)
            except TelegramError as exc:
                if exc.code == 429 and attempt < self._max_retries:
                    self._sleep(exc.retry_after if exc.retry_after is not None else self._interval)
                    continue
                raise
        return None  # 도달하지 않음

    def _wait_turn(self, chat: Any) -> None:
        with self._rate_lock:
            last = self._last_send.get(chat)
            if last is not None:
                gap = self._clock.monotonic() - last
                if gap < self._interval:
                    self._sleep(self._interval - gap)
            self._last_send[chat] = self._clock.monotonic()

    def download(self, file_id: str, dest_dir: Path, max_bytes: int) -> tuple[Path, int]:
        """파일을 임시 폴더에 받는다. 크기 한도를 넘으면 받지 않거나 받다가 끊는다. 이름은 임의 값이다."""
        info = self.call("getFile", {"file_id": file_id}) or {}
        size = info.get("file_size")
        if isinstance(size, int) and size > max_bytes:
            raise FileTooLarge(size, max_bytes)
        file_path = info.get("file_path")
        if not isinstance(file_path, str) or not file_path:
            raise TelegramError(0, "파일 경로를 받지 못함")
        dest_dir.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=dest_dir, prefix="tg-")  # 소유자만 읽고 쓰는 새 파일
        target = Path(name)
        written = 0
        try:
            with open(fd, "wb") as out:
                try:
                    with self._client.stream("GET", f"{self._base}/file/bot{self._token}/{file_path}",
                                             timeout=self._timeout) as resp:
                        if resp.status_code != 200:
                            raise TelegramError(resp.status_code, "파일을 받지 못함")
                        for chunk in resp.iter_bytes():
                            written += len(chunk)
                            if written > max_bytes:
                                raise FileTooLarge(written, max_bytes)
                            out.write(chunk)
                except httpx.HTTPError as exc:
                    raise TelegramError(0, f"연결 실패({type(exc).__name__})") from None
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target, written
