"""붙인 노하우의 효과 세기(작업 설계서 7단계). 기록된 평가와 확인 상태를 읽기만 하고, 아무것도 끄지 않는다."""

from __future__ import annotations

from datetime import date
from typing import Any

from ohbuba.dbconn import fetchall
from ohbuba.kernel import verify_status
from ohbuba.knowhow import match

BAD_METHOD = "방법이 나쁨"


def _by_run(kernel: Any, runs: list[int]) -> tuple[set[int], set[int]]:
    """(도움이 된 실행, 해로운 실행). "아쉬워요"가 앞선다. 평가도 확인도 없으면 어느 쪽도 아니다."""
    if not runs:
        return set(), set()
    verify_status.store(kernel)  # 표가 없으면 만든다
    db, marks = kernel._observer.db, ",".join("?" * len(runs))
    rated = fetchall(db, f"SELECT run_id, rating FROM item_ratings WHERE run_id IN ({marks})", runs)
    harmed = {r["run_id"] for r in rated if r["rating"] == verify_status.BAD}
    helped = {r["run_id"] for r in rated if r["rating"] == verify_status.GOOD}
    helped |= {r["run_id"] for r in fetchall(db,
        f"SELECT run_id FROM verify_results WHERE status = ? AND run_id IN ({marks})",
        ["확인됨", *runs])}
    return helped - harmed, harmed


def stats(kernel: Any, row: dict[str, Any]) -> dict[str, Any]:
    runs = [int(u["run_id"]) for u in row.get("uses") or []]
    helped, harmed = _by_run(kernel, runs)
    blamed = len(row.get("blamed") or [])
    return {"uses": len(runs), "helped": len(helped), "harmed": len(harmed), "blamed": blamed,
            "suspect": match.suspicious(len(runs), len(helped), len(harmed), blamed)}


def unused(row: dict[str, Any], created: str, since: str, today: str) -> bool:
    """90일 동안 안 썼는가. 기능을 켜기 전의 날짜는 세지 않는다(`since`)."""
    last = max([created[:10], since, *(u.get("date", "") for u in row.get("uses") or [])])
    try:
        return (date.fromisoformat(today) - date.fromisoformat(last)).days >= match.UNUSED_DAYS
    except ValueError:
        return False


def badge(kernel: Any, row: dict[str, Any], created: str, since: str, today: str) -> str:
    """기억 화면의 한 마디: 의심, 정리 제안, 승인 뒤 지켜보는 중."""
    found = stats(kernel, row)
    if found["suspect"]:
        return f"의심 · 붙인 {found['uses']}번 중 도움 {found['helped']}, 아쉬움 {found['harmed']}, 지목 {found['blamed']}"
    if unused(row, created, since, today):
        return f"{match.UNUSED_DAYS}일 동안 안 씀 · 정리 제안"
    if row.get("approved") and found["uses"] < match.WATCH_USES:
        return f"지켜보는 중 {found['uses']}/{match.WATCH_USES}"
    return ""


def blame(kernel: Any, run_id: int, refs: list[str], reasons: list[str]) -> None:
    """"방법이 나쁨"과 함께 고른 것만 지목으로 남긴다. 다시 평가하면 이번 값으로 바꾼다."""
    from ohbuba.config import ohbuba_home
    from ohbuba.knowhow import links

    home = ohbuba_home()
    for ref, row in links.load_meta(home).items():
        if not any(u.get("run_id") == run_id for u in row.get("uses") or []):
            continue
        picked = ref in refs and BAD_METHOD in reasons

        def change(line: dict[str, Any], picked: bool = picked) -> None:
            others = [r for r in line.get("blamed") or [] if r != run_id]
            line["blamed"] = [*others, run_id] if picked else others

        links.edit_meta(home, ref, change)


def rate_api(kernel: Any, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """평가 단추(POST /api/rating): 평가를 저장한 뒤, 고른 노하우가 함께 오면 지목을 남긴다."""
    status, body = verify_status.rate_item_api(kernel, data)
    picked = data.get("knowhow") if isinstance(data, dict) else None
    if status == 200 and isinstance(picked, list):
        reasons = data.get("reasons") if isinstance(data.get("reasons"), list) else []
        if data.get("rating") != verify_status.BAD:
            reasons = []
        blame(kernel, data["run_id"], [str(r) for r in picked], [str(r) for r in reasons])
    return status, body
