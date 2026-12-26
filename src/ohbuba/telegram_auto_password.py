"""텔레그램에서 자동 모드를 켤 때 받는 암호(지시서: feat/telegram-auto-password).

암호는 이 컴퓨터에서만 정하고 지운다. 텔레그램에는 정하기·바꾸기·지우기가 없다.
보호 폴더 `safety/`의 파일 하나에 솔트, pbkdf2 해시, 틀린 횟수, 차단 정보만 둔다(모델의 파일 도구가 읽거나 고치지 못한다).
암호 원문과 길이는 어디에도 저장하지 않는다. 판정(`judge`)은 시계를 받는 순수 함수다.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ohbuba.config import ohbuba_home
from ohbuba.fileio import write_private

# 아래 값은 임의로 정한 값이며 사용자 확인 전이다.
MAX_WRONG = 3  # 연속으로 이만큼 틀리면 차단
BLOCK_SEC = 15 * 60  # 차단 시간
MAX_BLOCKS = 2  # 성공 없이 차단이 이만큼 쌓이면 채널 잠금
_ROUNDS = 200_000  # telegram_lock.py와 같은 방식과 반복 횟수

OK, WRONG, BLOCKED, LOCK, NO_PASSWORD, EMPTY = "ok", "wrong", "blocked", "lock", "no_password", "empty"


@dataclass(frozen=True)
class State:
    salt: str = ""
    hash: str = ""
    created: float = 0.0
    failures: int = 0
    blocked_until: float = 0.0
    blocks: int = 0

    @property
    def has_password(self) -> bool:
        return bool(self.salt and self.hash)


def _file() -> Path:
    return ohbuba_home() / "safety" / "telegram_auto_password.json"


def _hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), _ROUNDS).hex()


def load() -> State:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return State()
    if not isinstance(data, dict):
        return State()
    try:
        return State(str(data.get("salt") or ""), str(data.get("hash") or ""), float(data.get("created") or 0),
                     int(data.get("failures") or 0), float(data.get("blocked_until") or 0), int(data.get("blocks") or 0))
    except (TypeError, ValueError):
        return State()


def _save(state: State) -> None:
    path = _file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    body: dict[str, Any] = {"salt": state.salt, "hash": state.hash, "created": state.created, "failures": state.failures,
                            "blocked_until": state.blocked_until, "blocks": state.blocks}
    write_private(path, json.dumps(body))


def judge(state: State, password: str | None, now: float) -> tuple[str, State]:
    """암호를 확인하고 (결과, 새 상태)를 돌려준다. 파일도 시계도 건드리지 않는 순수 함수."""
    if not state.has_password:
        return NO_PASSWORD, state
    if state.blocked_until > now:
        return BLOCKED, state  # 차단 중에는 암호를 받지 않는다(시도로 세지 않는다)
    if not password:
        return EMPTY, state
    if hmac.compare_digest(_hash(password, state.salt), state.hash):
        return OK, replace(state, failures=0, blocked_until=0.0, blocks=0)
    failures = state.failures + 1
    if failures < MAX_WRONG:
        return WRONG, replace(state, failures=failures)
    blocks = state.blocks + 1
    if blocks >= MAX_BLOCKS:  # 풀기는 컴퓨터에서만. 잠근 뒤 처음부터 다시 센다
        return LOCK, replace(state, failures=0, blocked_until=0.0, blocks=0)
    return BLOCKED, replace(state, failures=0, blocked_until=now + BLOCK_SEC, blocks=blocks)


def has_password() -> bool:
    return load().has_password


def blocked_left(now: float) -> float:
    """차단이 풀릴 때까지 남은 초(차단 중이 아니면 0)."""
    return max(0.0, load().blocked_until - now)


def check(password: str | None, now: float) -> str:
    """판정하고 상태를 파일에 남긴다. 결과는 OK, WRONG, BLOCKED, LOCK, NO_PASSWORD, EMPTY."""
    from ohbuba import config_store

    with config_store.WRITE_LOCK:  # 동시에 여러 번 보내 횟수를 넘기지 못하게
        state = load()
        result, new = judge(state, password, now)
        if new != state:
            _save(new)
        return result


def block_now(now: float) -> None:
    """잠그지 못했을 때: 차단 시간을 건다. 틀린 횟수는 0, 차단 횟수는 한 번 더 틀리면 다시 잠금을 시도하도록 둔다."""
    from ohbuba import config_store

    with config_store.WRITE_LOCK:
        state = load()
        if state.has_password:
            _save(replace(state, failures=0, blocked_until=now + BLOCK_SEC, blocks=MAX_BLOCKS - 1))


def set_password(password: str, now: float) -> None:
    """컴퓨터에서 정한다. 빈 값은 저장하지 않는다(관문이 무의미해진다). 틀린 횟수와 차단은 새로 시작한다."""
    if not password:
        raise ValueError("빈 암호는 정할 수 없습니다.")
    salt = secrets.token_hex(16)
    _save(State(salt, _hash(password, salt), now))


def clear() -> bool:
    """컴퓨터에서 지운다. 지우면 텔레그램에서 자동 모드를 켤 수 없다. 지운 게 있으면 True."""
    try:
        _file().unlink()
    except FileNotFoundError:
        return False
    return True
