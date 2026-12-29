"""멈춤 이유 기록(2F-50 PR-1): 작업이 멈출 때마다 같은 모양의 한 줄을 events 표에 남긴다.

종류는 `stop_reason`, 내용은 JSON 한 줄이다: 이유 코드, 한도의 설정 키(setting; 필드 이름을 key로 쓰면 비밀 가리기가 값을 지운다), 그때의 사용량과 한도, 단위.
대화 내용·명령 본문·경로 원문은 넣지 않는다(코드와 숫자만). 표·열 구조는 바꾸지 않는다(새 kind 값만 더함).
"""

from __future__ import annotations

import json
from typing import Any

EVENT_KIND = "stop_reason"

# 이유 코드 → 뜻. 기존 events 종류·runs.status 이름을 그대로 쓴다(새 이름은 loop_stop, model_error, repeat_fail).
REASONS: dict[str, str] = {
    "budget_limit": "하루 예산에 닿음",
    "time_limit": "한 번 작업 시간 한도에 닿음",
    "cost_limit": "한 번 작업 비용 한도에 닿음",
    "step_limit": "단계 수 한도에 닿음",
    "loop_stop": "같은 일 반복·진전 없음으로 멈춤",
    "approval_limit": "승인 대기 합계·건수 상한에 닿음",
    "approval_needed": "승인이 필요해 멈춤(예약 무인 실행)",
    "user_stop": "사용자가 멈춤",
    "context_limit": "맥락 크기 상한에 닿음",
    "check_failed": "완료 검사 실패로 멈춤",
    "paused": "공급자 문제로 일시 정지",
    "model_error": "모델 호출 실패로 멈춤",
    "tools_changed": "도구 목록이 바뀌어 멈춤",
    "internal_error": "내부 오류로 멈춤",
    "repeat_fail": "같은 호출이 연속으로 실패해 멈춤",
}
UNITS = ("usd", "min", "count", "tokens", "steps")


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(value, 4) if isinstance(value, float) else value


def detail(reason: str, key: str | None = None, used: Any = None, limit: Any = None, unit: str | None = None,
           cause: str | None = None) -> str:
    """기록할 JSON 한 줄. 모르는 이유 코드는 ValueError(기록 쪽에서 삼킨다). 숫자가 아닌 값은 뺀다."""
    if reason not in REASONS:
        raise ValueError(f"모르는 멈춤 이유: {reason}")
    body: dict[str, Any] = {"reason": reason}
    if key:
        body["setting"] = str(key)[:80]
    for name, value in (("used", used), ("limit", limit)):
        if _num(value) is not None:
            body[name] = _num(value)
    if unit in UNITS:
        body["unit"] = unit
    if cause:
        body["cause"] = str(cause)[:40]
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def parse(text: str) -> dict[str, Any] | None:
    """기록 한 줄을 읽는다(읽기 전용 도구와 시험용). 형식이 아니면 None."""
    try:
        body = json.loads(text)
    except (TypeError, ValueError):
        return None
    return body if isinstance(body, dict) and body.get("reason") in REASONS else None
