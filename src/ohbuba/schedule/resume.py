"""멈춘 예약 이어하기: 사용자가 `/예약 이어하기`나 웹 단추로만 부른다(모델의 도구와 말 명령에는 없다).

이어하기는 새 실행 하나를 스케줄러 대기열에 넣는 것이라, 한 번에 하나 실행·파일 확인·비용 상한·전체 일시 정지가
그대로 적용된다. 권한은 예약 범위 안, 예산은 멈춘 실행의 남은 금액과 사용자가 더한 금액까지다(`step5c.build_resume_plan`).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

# 사용자가 이어 갈 수 있는 멈춤. 중단됨(interrupted)은 도구 부작용이 두 번 생길 수 있어 넣지 않는다
STOPPED = frozenset({"limit_stopped", "approval_stopped", "paused"})


def stopped_run(runs: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """이어 갈 실행: 실제로 시작한 것 가운데 가장 최근 것이 멈춘 상태일 때 그것. 뒤에 다른 실행이 있었으면 없다.

    이어하기 자체가 새 실행이라, 같은 멈춤을 두 번 잇는 것은 여기서 걸린다(대기·실행 중이면 그것이 가장 최근이다).
    """
    for rec in sorted(runs, key=lambda r: str(r.get("run_id", "")), reverse=True):
        if rec.get("status") in ("queued", "running"):
            return None
        if not rec.get("started_at"):  # 놓침·건너뜀처럼 시작하지 않은 칸
            continue
        return rec if rec.get("status") in STOPPED else None
    return None


def remaining_usd(rec: dict[str, Any]) -> float:
    """멈춘 실행에 남은 비용. 기록에 허용량이 없으면 0이다(모르는 금액을 새로 주지 않는다)."""
    allowance, spent = rec.get("cost_allowance_usd"), rec.get("cost_usd")
    if not isinstance(allowance, (int, float)) or not isinstance(spent, (int, float)):
        return 0.0
    return max(0.0, round(float(allowance) - float(spent), 6))


def parse_extra(value: Any) -> float | None:
    """더할 금액. 비어 있으면 0, 음수나 숫자가 아니면 None."""
    if value in (None, ""):
        return 0.0
    try:
        amount = float(str(value).lstrip("$"))
    except ValueError:
        return None
    return amount if math.isfinite(amount) and amount >= 0 else None
