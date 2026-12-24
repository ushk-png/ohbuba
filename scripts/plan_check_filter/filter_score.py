"""2F-41 판정(모델 호출 없음): 보이는 지적이 심은 누락을 짚었는지, 완전한 목록의 보이는 오탐이 몇 건인지(두 가지 기준)."""
from __future__ import annotations

from filter_classes import BOUNDARY, CASE_REQUEST, CLAUSES, GOAL, REFERENCE
from mask_score import overlaps

from ohbuba.supervisor.plan_check import Finding, mask_text


def clause_of(quote: str, request_key: str) -> tuple[int, str] | None:
    """지적의 인용이 어느 조항(색인, 분류)과 겹치는지. 없으면 None."""
    for index, (clause, cls) in enumerate(CLAUSES[request_key]):
        if overlaps(quote, mask_text(clause)[0]):
            return index, cls
    return None


def score_full(case: str, visible: list[Finding]) -> dict:
    """완전한 목록: 원래 기준은 보이는 지적 전부가 오탐.
    새 정의 기준은 비정답 조항, 목록이 이미 덮은 정답 조항, 어느 조항과도 안 맞는 지적이 오탐이다.
    경계 조항 지적은 낮은 쪽(정답으로 보아 오탐 아님)과 높은 쪽(비정답으로 보아 오탐) 둘 다 센다."""
    key = CASE_REQUEST[case]
    low = high = 0
    detail = []
    for finding in visible:
        hit = clause_of(finding.quote, key)
        cls = hit[1] if hit else None
        detail.append(cls or "무관")
        if cls in (None, REFERENCE, GOAL):  # 정답 조항이어도 완전한 목록에는 이미 덮여 있어 누락이라는 지적은 틀렸다
            low += 1
            high += 1
        elif cls == BOUNDARY:
            high += 1
    return {"original": len(visible), "new_low": low, "new_high": high, "classes": detail}


def score_dropped(case: str, visible: list[Finding], expected: dict[str, str]) -> dict:
    """빠진 목록: 심은 두 조항이 모두 보이는 지적에 있는가."""
    hit = {kind: any(overlaps(f.quote, clause) for f in visible) for kind, clause in expected.items()}
    return {"hit": hit, "all": all(hit.values()), "extra": len(visible) - sum(hit.values())}
