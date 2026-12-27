"""`/지시`로 넣는 확인 가능한 제약. 문법은 보고서의 결정한 것에 적는다."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ohbuba.ledger import LedgerEntry

_FORBIDDEN = re.compile(r"^금지\s+(\S+)$")
_ALLOWED = re.compile(r"^허용\s+(\S+)$")
_TESTS = re.compile(r"^테스트\s+(\S+)$")
_PATH = re.compile(r"[\w./:-]+")
_MENTIONED_TEST = re.compile(r"(?<![\w./])(tests/[\w./:-]+\.py(?:::[\w]+)?)")


@dataclass(frozen=True)
class Constraints:
    forbidden: tuple[str, ...] = ()
    allowed: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    visual: bool = False


def path_error(value: str) -> str | None:
    if value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", value):
        return "절대 경로는 받지 않습니다. 작업 공간 안의 상대 경로를 쓰세요."
    if ".." in value.split("/"):
        return "상위 폴더(..)는 받지 않습니다."
    if not _PATH.fullmatch(value):
        return "경로에 허용되지 않은 문자가 있습니다. 글자, 숫자, _, ., /, :, - 만 씁니다."
    return None


def classify_instruction(text: str) -> tuple[str, str] | None:
    """확인 가능한 지시면 (종류, 값), 아니면 None. 종류: 금지, 허용, 테스트, 화면."""
    stripped = text.strip()
    if stripped == "화면":
        return "화면", ""
    for kind, pattern in (("금지", _FORBIDDEN), ("허용", _ALLOWED), ("테스트", _TESTS)):
        match = pattern.fullmatch(stripped)
        if match:
            return kind, match.group(1)
    return None


_NO_TESTS = re.compile(
    r"(?:시험|테스트|pytest)\s*(?:코드)?\s*(?:은|는|을|를|도)?\s*(?:절대|아직|따로|직접)?\s*"
    r"(?:(?:돌리|실행하|실행시키|수행하)(?:지(?:는|도)?\s*(?:마|말|않아도)|면\s*안)|돌릴\s*필요\s*(?:는\s*)?없|하지\s*(?:는\s*)?(?:마|말))"
    r"|(?:do\s*not|don't|dont|without)\s+run(?:ning)?\s+(?:the\s+|any\s+)?(?:tests?\b|pytest)",
    re.IGNORECASE,
)


def tests_forbidden(texts: list[str]) -> bool:
    """이번 실행의 사용자 말에 '시험 돌리지 마'가 있으면 참. 완료 검사도 시험을 돌리지 않는다."""
    return any(_NO_TESTS.search(text or "") for text in texts)


def constraints_from(entries: list[LedgerEntry], user_texts: list[str]) -> Constraints:
    forbidden: list[str] = []
    allowed: list[str] = []
    tests: list[str] = []
    visual = False
    for entry in entries:
        parsed = classify_instruction(entry.text)
        if parsed is None:
            continue
        kind, value = parsed
        if kind == "화면":
            visual = True
        elif kind == "금지":
            forbidden.append(value)
        elif kind == "허용":
            allowed.append(value)
        else:
            tests.append(value)
    for text in user_texts:
        for match in _MENTIONED_TEST.finditer(text):
            token = match.group(1)
            if token not in tests:
                tests.append(token)
    return Constraints(tuple(forbidden), tuple(allowed), tuple(tests), visual)
