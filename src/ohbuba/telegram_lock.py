"""텔레그램 채널 잠금과 본인 확인 질문(감독관 설계서 Rev 1.23의 1절, 12절 6-1).

잠금 상태는 설정 `channels.telegram.locked`(폰의 /잠금과 같은 값)이고, 풀기는 이 컴퓨터에서만 한다.
질문과 답 해시는 보호 폴더 `safety/`에 둔다(모델의 파일 도구가 읽거나 고치지 못한다). 답 원문은 저장하지 않는다.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import unicodedata
from pathlib import Path
from typing import Any

from ohbuba import config_store
from ohbuba.config import ohbuba_home
from ohbuba.fileio import write_private

# 아래 두 값은 설계서 권장값이거나 임의로 정한 값이며 사용자 확인 전이다.
MAX_TRIES = 3  # 이만큼 틀리면 질문으로는 못 풀고 직접 풀기만 된다
MAX_QUESTIONS = 5
_ROUNDS = 200_000

OK, WRONG, EXHAUSTED, NONE = "ok", "wrong", "exhausted", "none"
TEXT = {
    OK: "잠금을 풀었습니다.",
    WRONG: "답이 맞지 않습니다.",
    EXHAUSTED: f"{MAX_TRIES}번 틀려 질문으로는 풀 수 없습니다. 이 컴퓨터에서 직접 푸세요(ohbuba telegram unlock).",
    NONE: "정해 둔 본인 확인 질문이 없습니다.",
}


def _file() -> Path:
    return ohbuba_home() / "safety" / "telegram_unlock.json"


def _load() -> dict[str, Any]:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict[str, Any]) -> None:
    path = _file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(path, json.dumps(data, ensure_ascii=False))


def _normal(answer: str) -> str:
    """대소문자, 앞뒤·중복 공백, 한글 자모 분리(macOS 입력) 차이는 같은 답으로 본다."""
    return " ".join(unicodedata.normalize("NFC", answer).casefold().split())


def _hash(answer: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", _normal(answer).encode(), bytes.fromhex(salt), _ROUNDS).hex()


def questions() -> list[str]:
    return [str(item.get("q", "")) for item in _load().get("items") or []]


def tries_left() -> int:
    return max(0, MAX_TRIES - int(_load().get("failures") or 0))


def is_locked(config_path: Path | None = None) -> bool:
    raw = config_store.read_raw(config_store.config_file(config_path))
    return bool((((raw.get("channels") or {}).get("telegram") or {})).get("locked"))


def set_questions(pairs: list[tuple[str, str]], *, config_path: Path | None = None) -> None:
    """질문과 답을 새로 정한다. 잠긴 동안에는 바꾸지 않는다(질문을 갈아 끼워 푸는 일을 막는다)."""
    if is_locked(config_path):
        raise ValueError("잠긴 동안에는 질문을 바꿀 수 없습니다. 먼저 잠금을 푸세요.")
    if not 1 <= len(pairs) <= MAX_QUESTIONS:
        raise ValueError(f"질문은 1개에서 {MAX_QUESTIONS}개까지 정합니다.")
    items = []
    for question, answer in pairs:
        if not question.strip() or not _normal(answer):
            raise ValueError("질문과 답을 모두 입력하세요.")
        salt = secrets.token_hex(16)
        items.append({"q": question.strip(), "salt": salt, "hash": _hash(answer, salt)})
    _save({"items": items, "failures": 0})


def lock(config_path: Path | None = None) -> None:
    config_store.update({"channels.telegram.locked": True}, path=config_path)


def unlock(config_path: Path | None = None) -> None:
    """직접 풀기. 틀린 횟수도 지운다."""
    config_store.update({"channels.telegram.locked": False}, path=config_path)
    data = _load()
    if data.get("failures"):
        _save({**data, "failures": 0})


def unlock_with_answers(answers: list[str], *, config_path: Path | None = None) -> str:
    """모든 답이 맞으면 푼다. 어느 답이 틀렸는지는 알려 주지 않는다."""
    with config_store.WRITE_LOCK:  # 동시에 여러 번 보내 횟수를 넘기지 못하게
        data = _load()
        items = data.get("items") or []
        if not items:
            return NONE
        if tries_left() <= 0:
            return EXHAUSTED
        matches = [hmac.compare_digest(_hash(str(a), item["salt"]), item["hash"]) for a, item in zip(answers, items, strict=False)]
        if len(answers) != len(items) or not all(matches):
            _save({**data, "failures": int(data.get("failures") or 0) + 1})
            return EXHAUSTED if tries_left() <= 0 else WRONG
        unlock(config_path)
        return OK
