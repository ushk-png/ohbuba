"""페어링: 6자리 일회용 코드(5분 유효, 3번 틀리면 폐기). 코드는 터미널에만 보여 주고 채팅으로 보내지 않는다."""

from __future__ import annotations

import secrets

from ohbuba.clock import Clock

# 딥링크 start 파라미터는 A-Z, a-z, 0-9, _, - 만 쓰고 64자까지다(https://core.telegram.org/bots/features)
START_PARAM_MAX = 64


class Pairing:
    PAIRED = "paired"
    WRONG = "wrong"
    EXPIRED = "expired"
    DISCARDED = "discarded"  # 시도 횟수를 다 써서 폐기
    NONE = "none"  # 진행 중인 코드가 없음

    def __init__(self, clock: Clock, *, digits: int = 6, ttl_min: float = 5, max_attempts: int = 3) -> None:
        self._clock = clock
        self.digits = digits
        self.ttl_sec = ttl_min * 60
        self.max_attempts = max_attempts
        self._code: str | None = None
        self._expires = 0.0
        self._attempts = 0

    def new_code(self) -> str:
        """새 코드를 만들고 이전 코드는 버린다. 돌려준 코드는 호출한 쪽이 터미널에만 보여 준다."""
        self._code = f"{secrets.randbelow(10 ** self.digits):0{self.digits}d}"
        self._expires = self._clock.time() + self.ttl_sec
        self._attempts = 0
        return self._code

    @property
    def active(self) -> bool:
        return self._code is not None and self._clock.time() < self._expires

    @property
    def expires_at(self) -> float | None:
        return self._expires if self._code is not None else None

    def discard(self) -> None:
        self._code = None

    def try_code(self, text: str) -> str:
        if self._code is None:
            return self.NONE
        if self._clock.time() >= self._expires:
            self.discard()
            return self.EXPIRED
        if secrets.compare_digest(text.strip().encode(), self._code.encode()):
            self.discard()  # 한 번만 유효
            return self.PAIRED
        self._attempts += 1
        if self._attempts >= self.max_attempts:
            self.discard()
            return self.DISCARDED
        return self.WRONG


def deep_link(bot_username: str, code: str) -> str:
    """폰에서 열 링크. 열면 봇이 '/start 코드'를 받는다."""
    if not code or len(code) > START_PARAM_MAX or not all(c.isascii() and (c.isalnum() or c in "_-") for c in code):
        raise ValueError("start 파라미터는 영문, 숫자, _, - 로 64자 이하여야 합니다")
    return f"https://t.me/{bot_username}?start={code}"
