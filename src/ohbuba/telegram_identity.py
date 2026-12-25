"""텔레그램 의심 잠금과 본인 확인 질문(감독관 설계서 Rev 1.22, 12절 6-1).

질문과 답은 이 컴퓨터의 설정 화면에서만 만든다. 답은 소금을 넣은 느린 해시(hashlib.scrypt)로만 저장하고 다시 보여 주지
않는다. 파일은 ~/.ohbuba/safety/(보호 폴더, 모델 도구로 읽거나 쓸 수 없음)에 둔다. 잠금 종류, 틀린 횟수, 대기 시각도
여기에 두어 다시 시작해도 남는다. 본인 확인은 '의심 잠금'만 푼다. 사용자가 건 /잠금은 이 컴퓨터에서만 푼다.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import unicodedata
from pathlib import Path
from typing import Any

from ohbuba.config import ohbuba_home
from ohbuba.fileio import write_private

MIN_QUESTIONS, MAX_QUESTIONS, ASKED = 3, 10, 2
MAX_FAILS = 3
WAIT_SEC = (30, 120)  # 첫째, 둘째 틀림 뒤의 대기
SUSPICION = "suspicion"


def path() -> Path:
    return ohbuba_home() / "safety" / "telegram_identity.json"


def load() -> dict[str, Any]:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    return {"questions": list(data.get("questions") or []), "kind": str(data.get("kind") or ""),
            "detail": str(data.get("detail") or ""), "fails": int(data.get("fails") or 0),
            "wait_until": float(data.get("wait_until") or 0)}


def _save(data: dict[str, Any]) -> None:
    path().parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_private(path(), json.dumps(data, ensure_ascii=False))


def _hash(answer: str, salt: bytes) -> str:
    tidy = " ".join(unicodedata.normalize("NFC", answer).split()).casefold()
    return hashlib.scrypt(tidy.encode("utf-8"), salt=salt, n=2**14, r=8, p=1).hex()


def set_questions(pairs: list[tuple[str, str]]) -> str | None:
    """질문과 답을 통째로 바꾼다. 거절 이유를 돌려주고, 저장했으면 None."""
    pairs = [(str(q).strip(), str(a).strip()) for q, a in pairs if str(q).strip() or str(a).strip()]
    if not MIN_QUESTIONS <= len(pairs) <= MAX_QUESTIONS:
        return f"질문은 {MIN_QUESTIONS}개 이상 {MAX_QUESTIONS}개 이하입니다(권장 5개)."
    if any(not q or not a for q, a in pairs):
        return "질문과 답을 모두 적어 주세요."
    rows = []
    for q, a in pairs:
        salt = secrets.token_bytes(16)
        rows.append({"q": q[:200], "salt": salt.hex(), "hash": _hash(a, salt)})
    _save({**load(), "questions": rows})
    return None


def count() -> int:
    return len(load()["questions"])


def set_lock(kind: str, detail: str = "") -> None:
    """잠금 종류를 적고 틀린 횟수를 처음으로 돌린다. kind가 비면 잠금 표시를 지운다."""
    data = load()
    if not kind and not data["kind"]:
        return
    _save({**data, "kind": kind, "detail": detail, "fails": 0, "wait_until": 0})


def pick() -> list[tuple[int, str]]:
    """물을 질문 두 개(번호, 글). 질문이 없으면 빈 목록."""
    rows = load()["questions"]
    if len(rows) < ASKED:
        return []
    return [(i, str(rows[i]["q"])) for i in secrets.SystemRandom().sample(range(len(rows)), ASKED)]


def check(index: int, answer: str) -> bool:
    row = load()["questions"][index]
    return hmac.compare_digest(_hash(answer, bytes.fromhex(row["salt"])), row["hash"])


def fail(now: float) -> int:
    """틀림 하나를 적고 지금까지의 횟수를 돌려준다."""
    data = load()
    fails = data["fails"] + 1
    wait = WAIT_SEC[min(fails, len(WAIT_SEC)) - 1]
    _save({**data, "fails": fails, "wait_until": now + wait})
    return fails
