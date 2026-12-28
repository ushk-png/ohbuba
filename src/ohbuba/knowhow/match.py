"""노하우 조건 대조와 판정(작업 설계서 7단계). 모델을 부르지 않는 코드 판정만 둔다.

조건은 유형(이해 기록의 번호), 파일 확장자, 핵심어 1~3개, 쓰지 말아야 할 말이다.
적은 조건의 갈래는 모두 맞아야 하고, 한 갈래 안에서는 하나만 맞으면 된다.
"""

from __future__ import annotations

import re
from typing import Any

from ohbuba.kernel.intent import TYPES
from ohbuba.knowhow.store import reject_reason
from ohbuba.safety.secrets import redact
from ohbuba.supervisor import improve_memo

PER_REQUEST = 2       # 한 요청에 새로 붙이는 수(일반 노하우와 경험 메모 합쳐서)
MIN_USES = 5          # 이만큼 붙인 뒤에야 비율로 의심한다(임시값)
BLAMED_TWICE = 2      # "방법이 나쁨"으로 지목된 횟수
WATCH_USES = 10       # 승인 뒤 지켜보는 수
UNUSED_DAYS = 90      # 이만큼 안 쓰면 정리 제안(임시값)
MAX_WORDS = 3
_EXT = re.compile(r"[\w)\]]\.([A-Za-z][A-Za-z0-9]{0,7})(?![\w./])")
_URL = re.compile(r"https?://[^\s<>\"'`)\]]+")
# 한 번뿐인 사실 수정: 짧은 말에 "A가 아니라 B" 꼴이 있고, 되풀이를 뜻하는 말이 없다
_FACT = re.compile(r"아니라|아니고|아니야|오타|이름|철자|맞춤법|날짜|숫자|→|->")
_HABIT = re.compile(r"항상|언제나|다음부터|앞으로|매번|먼저|때는|때마다|확인하고|확인해|방법|순서|절차")
FACT_CHARS = 60


def words_of(raw: Any, limit: int = MAX_WORDS) -> list[str]:
    """쉼표로 나눈 글이나 목록을 낱말 목록으로(빈 것·겹친 것 제외)."""
    parts = raw.split(",") if isinstance(raw, str) else raw if isinstance(raw, list) else []
    out: list[str] = []
    for part in parts:
        word = " ".join(str(part).split()).lower()[:40]
        if word and word not in out:
            out.append(word)
    return out[:limit]


def conditions(types: Any, exts: Any, words: Any, avoid: Any) -> dict[str, list]:
    numbers = [t for t in (types if isinstance(types, list) else [])
               if type(t) is int and 0 < t < len(TYPES)]  # 0(미정)은 조건이 아니다
    suffixes = [e.lstrip(".") for e in words_of(exts, 8)]
    return {"types": sorted(set(numbers)), "exts": [e for e in suffixes if e.isalnum()],
            "words": words_of(words), "avoid": words_of(avoid)}


def exts_in(text: str) -> list[str]:
    return sorted({m.lower() for m in _EXT.findall(_URL.sub(" ", text or ""))})


def match(cond: dict[str, Any], text: str, types: list[int]) -> tuple[int, int] | None:
    """(조건이 맞았는가, 유형이 맞았는가). 붙이지 않을 것이면 None."""
    low = (text or "").lower()
    if any(word in low for word in cond.get("avoid") or []):
        return None
    wanted_types, exts, words = (cond.get(k) or [] for k in ("types", "exts", "words"))
    if wanted_types and not set(wanted_types) & set(types):
        return None
    if exts and not set(exts) & set(exts_in(text)):
        return None
    if words and not any(word in low for word in words):
        return None
    return int(bool(wanted_types or exts or words)), int(bool(wanted_types))


def suspicious(uses: int, helped: int, harmed: int, blamed: int) -> bool:
    """의심 표시(끄지는 않는다)."""
    return blamed >= BLAMED_TWICE or (uses >= MIN_USES and harmed > helped)


def plain(text: str) -> str:
    return " ".join((text or "").lower().split()).rstrip(".!")


def similar(a_text: str, a: dict[str, Any], b_text: str, b: dict[str, Any]) -> bool:
    """정리한 글이 같거나, 유형이 같고 핵심어가 2개 이상 겹친다."""
    if plain(a_text) == plain(b_text):
        return True
    return bool(set(a.get("types") or []) & set(b.get("types") or [])
                and len(set(a.get("words") or []) & set(b.get("words") or [])) >= 2)


def one_off_fact(said: str) -> bool:
    text = " ".join((said or "").split())
    return bool(len(text) <= FACT_CHARS and _FACT.search(text) and not _HABIT.search(text))


def line_problem(text: str) -> str | None:
    """후보함에서 승인하는 한 줄: 저장 검사에 더해 경로·주소·비밀이 없어야 한다."""
    if not text.strip():
        return "내용이 비어 있습니다"
    if improve_memo._PATHLIKE.search(text):
        return "경로·주소·메일 주소는 적을 수 없습니다"
    if redact(text) != text:
        return "비밀로 보이는 값이 있습니다"
    return reject_reason(text)


def sources(said: str, attached: list[str]) -> str:
    """승인 카드에 보일 출처: 웹 주소(물음표 뒤는 뺀다)와 첨부 문서 이름. 내 컴퓨터의 경로는 적지 않는다."""
    found = [u.split("?")[0].split("#")[0].rstrip(".,") for u in _URL.findall(said or "")]
    found = [u for u in found if "@" not in u.split("://", 1)[1].split("/")[0]]  # 주소 속 계정 정보
    names = [n.replace("\\", "/").rsplit("/", 1)[-1] for n in attached]
    out = list(dict.fromkeys(x for x in [*found, *names] if x))
    return redact(", ".join(out[:3]))[:300]
