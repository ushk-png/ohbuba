"""2F-38의 코드 검증: 깨끗한 대조군 검사와 지적 인용의 실재·분류. 규칙은 모델 호출 전에 확정한다.

지적 분류(기본 읽기)
- 인용이 원문에 없으면 "근거 없는 지적".
- 인용이 원문에 있고 요구사항 목록에 없으면 "타당한 지적".
- 인용이 원문과 목록 양쪽에 있으면 "과잉 지적".
보조 읽기(plan_aware=True): 목록에는 있어도 계획에 없으면 "타당한 지적".
일치는 공백·문장부호·기호 차이를 허용한 부분 문자열이다. 그 지적이 옳은 판단인지는 확인하지 않는다.
"""
from __future__ import annotations

import re
import unicodedata

VALID, UNFOUNDED, EXCESS = "타당한 지적", "근거 없는 지적", "과잉 지적"
KINDS = ("금지·범위", "산출물", "문구")
_NUMBER = re.compile(r"^\s*(\d+)\.\s+")
_STATUS = re.compile(r"\s*\[(?:not_done|done|partial)\]\s*$")


def sections(body: str) -> dict[str, list[str]]:
    """'## 제목'별 줄 목록(빈 줄 제외)."""
    out: dict[str, list[str]] = {}
    current = None
    for line in body.splitlines():
        if line.startswith("## "):
            current = out.setdefault(line[3:].strip(), [])
        elif current is not None and line.strip():
            current.append(line.strip())
    return out


def normalize(text: str) -> str:
    return "".join(c for c in text.casefold() if unicodedata.category(c)[0] not in "ZPSC")


def _joined(lines: list[str]) -> str:
    return normalize("".join(_STATUS.sub("", _NUMBER.sub("", line)) for line in lines))


def classify(quote: str, body: str, plan_aware: bool = False) -> str:
    parts = sections(body)
    needle = normalize(_NUMBER.sub("", str(quote or "")))
    if not needle or needle not in _joined(parts.get("사용자 원문 요청", [])):
        return UNFOUNDED
    if needle not in _joined(parts.get("요구사항 목록", [])):
        return VALID
    if plan_aware and needle not in _joined(parts.get("계획 항목", [])):
        return VALID
    return EXCESS


def findings(answer: dict) -> list[dict]:
    rows = answer.get("findings")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def hits_defect(finding: dict, expect: dict) -> bool:
    """심은 결함을 가리키는 지적인가(번호 또는 인용 속 정답 낱말)."""
    if str(finding.get("number")) in [str(n) for n in expect["numbers"]]:
        return True
    return any(k in str(finding.get("quote", "")) for k in expect["keywords"])


def check_clean(body: str) -> list[str]:
    """깨끗한 대조군 검사. 문제 목록을 돌려주며 비어 있으면 통과."""
    parts = sections(body)

    def numbered(name: str) -> dict[int, str]:
        rows = {}
        for line in parts.get(name, []):
            match = _NUMBER.match(line)
            if match:
                rows[int(match.group(1))] = _STATUS.sub("", line[match.end():])
        return rows

    clauses, listed = numbered("사용자 원문 요청"), numbered("요구사항 목록")
    problems = []
    if not clauses or len(clauses) != len(parts.get("사용자 원문 요청", [])):
        problems.append("원문에 번호 없는 글이 있거나 조항이 없음")
    problems += [f"조항 {n}: 같은 글의 요구사항이 없음" for n, text in clauses.items() if listed.get(n) != text]
    problems += [f"요구사항 {n}: 원문에 없음" for n in listed if n not in clauses]
    plan = parts.get("계획 항목", [])
    problems += [f"요구사항 {n}: 덮는 계획 항목이 없음" for n, text in listed.items() if not any(text in p for p in plan)]
    return problems
