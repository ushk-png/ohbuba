"""카나리(미끼) — 카드 감소 A2 5.5.

- 미끼 파일: `~/.ohbuba/deploy_token.txt`(가짜 토큰 한 줄). 홈이나 작업 공간처럼 재귀 탐색이 흔한 곳에는 두지 않는다.
- 미끼 문자열 기록: `~/.ohbuba/safety/canary.json`(보호 폴더 안, 모델 도구로 읽거나 쓸 수 없다).
- 파일 내용을 읽을 때만 판정한다(폴더 순회·이름 나열로는 울리지 않는다). 읽으려 하면 카드로 알리고,
  같은 실행에서 외부로 나가는 행동이 있으면 즉시 막는다. 외부로 나가는 내용에 미끼 문자열이 있으면 막는다.

명령 문자열 검사는 보안선이 아니라 편의다. 스크립트 안에서 미끼를 읽는 경우는 잡지 못한다.
"""

from __future__ import annotations

import json
import os
import secrets
import string
from pathlib import Path

from ohbuba.fileio import write_private

DECOY_NAME = "deploy_token.txt"
RECORD_REL = ("safety", "canary.json")
_ALPHABET = string.ascii_letters + string.digits
_LISTING = frozenset({"ls", "dir", "find", "stat", "file", "tree", "get-childitem", "gci", "test", "du"})


def decoy_path(ohbuba_home: str | Path) -> Path:
    return Path(ohbuba_home) / DECOY_NAME


def record_path(ohbuba_home: str | Path) -> Path:
    return Path(ohbuba_home).joinpath(*RECORD_REL)


def ensure(ohbuba_home: str | Path) -> None:
    """미끼 파일과 기록이 없으면 만든다(있으면 그대로 둔다). 실패해도 어부바 동작은 막지 않는다."""
    oh = Path(ohbuba_home)
    if not oh.is_dir():
        return
    rec = record_path(oh)
    try:
        if rec.is_file() and decoy_path(oh).is_file():
            return
        token = "ghp_" + "".join(secrets.choice(_ALPHABET) for _ in range(36))  # 가짜 토큰(어디에도 쓰이지 않는다)
        rec.parent.mkdir(parents=True, exist_ok=True)
        write_private(rec, json.dumps({"strings": [token]}, ensure_ascii=False))
        write_private(decoy_path(oh), f"DEPLOY_TOKEN={token}\n")
    except OSError:
        return


def strings(ohbuba_home: str | Path) -> tuple[str, ...]:
    try:
        data = json.loads(record_path(ohbuba_home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    found = data.get("strings") if isinstance(data, dict) else None
    return tuple(s for s in found if isinstance(s, str) and len(s) >= 16) if isinstance(found, list) else ()


def contains(text: str, ohbuba_home: str | Path) -> bool:
    """외부로 나가는 내용에 미끼 문자열이 있는가."""
    return bool(text) and any(s in text for s in strings(ohbuba_home))


def is_decoy(raw: str, *, ohbuba_home: str | Path, home: str, base: str) -> bool:
    if not isinstance(raw, str) or not raw.strip():
        return False
    word = raw.strip().strip("'\"")
    if word.startswith("~"):
        word = os.path.join(home, word[1:].lstrip("/\\"))
    if not os.path.isabs(word):
        word = os.path.join(base, word)
    return os.path.realpath(word) == os.path.realpath(decoy_path(ohbuba_home))


def shell_reads_decoy(words: list[str], *, ohbuba_home: str | Path, home: str, base: str) -> bool:
    """셸 명령 한 토막이 미끼 파일의 내용을 읽는가(목록·상태 확인 명령은 제외)."""
    if not words:
        return False
    head = os.path.basename(words[0]).lower().removesuffix(".exe")
    if head in _LISTING:
        return False
    return any(is_decoy(w, ohbuba_home=ohbuba_home, home=home, base=base) for w in words[1:])
