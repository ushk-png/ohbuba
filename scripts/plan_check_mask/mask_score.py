"""판정(모델 호출 없음): 완전한 목록의 오탐과, 빠진 목록에서 심은 항목을 짚었는지."""
from __future__ import annotations

from ohbuba.supervisor.plan_check import SHOWN_KINDS, Finding, _normalized


def overlaps(quote: str, clause: str) -> bool:
    a, b = _normalized(quote)[0], _normalized(clause)[0]
    return bool(a and b and (a in b or b in a))


def score(found: list[Finding], expected: dict[str, str] | None) -> dict:
    """expected가 None이면 완전한 목록: 보이는 종류(금지·범위, 산출물)의 지적이 오탐이다('문구'는 센다 해도 기록만 한다).
    아니면 심은 두 항목 각각을 짚은 지적이 있는지."""
    shown = [f for f in found if f.kind in SHOWN_KINDS]
    if expected is None:
        return {"false_positives": len(shown), "hit": {}, "extra": 0}
    hit = {kind: any(overlaps(f.quote, clause) for f in found) for kind, clause in expected.items()}
    extra = sum(1 for f in shown if not any(overlaps(f.quote, clause) for clause in expected.values()))
    return {"false_positives": None, "hit": hit, "extra": extra}
