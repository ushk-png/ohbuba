"""작은 모델이 헛돌지 않게 하는 코드 장치 두 가지. kernel/loop.py에는 호출 한 줄씩만 둔다.

1. 같은 실패 호출 차단: 같은 도구를 같은 인자로 두 번 같은 이유로 실패했고 그 사이에 바뀐 것이 없으면
   세 번째는 실행하지 않는다. 막기만 하며 승인 규칙은 바꾸지 않는다.
2. 단계 순서 강제(설정 plan.enforce_steps, 기본 꺼짐): 계획의 완료 표시는 성공한 도구 실행 뒤에 한 단계씩만 하고,
   남은 단계가 있으면 최종 답을 한 번 되돌린다.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from ohbuba.kernel.work_contract import NOTICE_HEAD, ends_with_question

BLOCK_AFTER_FAILS = 2  # 같은 실패가 이만큼 쌓이면 다음 같은 호출은 실행하지 않는다
BLOCKED_TEXT = (
    "오류: 같은 호출을 실행하지 않음\n"
    f"이유: 같은 도구를 같은 인자로 {BLOCK_AFTER_FAILS}번 같은 이유로 실패했고 그 뒤로 바뀐 것이 없습니다.\n"
    "다음: 인자나 방법을 바꾸거나 원인을 먼저 고치세요. 방법이 없으면 사용자에게 알리세요."
)
# 시간이 지나면 저절로 풀릴 수 있는 실패는 세지 않는다
_TRANSIENT = re.compile(r"시간 초과|시간 안에|연결하지 못|요청이 너무 많|HTTP (?:429|5\d\d)|다른 대화가")


def failure_signature(text: str) -> str | None:
    """실패 결과의 지문. 걸린 시간처럼 매번 달라지는 숫자는 같게 본다. 일시적 실패면 None."""
    if _TRANSIENT.search(text):
        return None
    return hashlib.sha256(re.sub(r"\d+", "#", text).encode("utf-8", "replace")).hexdigest()[:16]


def blocking(raw: dict[str, Any]) -> bool:
    return (raw.get("guards") or {}).get("block_repeats", True) is not False


def is_blocked(failed: dict[str, tuple[str, int]], key: str) -> bool:
    return failed.get(key, ("", 0))[1] >= BLOCK_AFTER_FAILS


def note_result(failed: dict[str, tuple[str, int]], key: str, *, ok: bool, changed: bool, text: str) -> None:
    """실행한 호출 하나를 반영한다. changed(쓰기 성공)면 상황이 바뀐 것이므로 실패 기록을 모두 지운다."""
    if ok:
        if changed:
            failed.clear()
        else:
            failed.pop(key, None)
        return
    signature = failure_signature(text)
    if signature is None:
        failed.pop(key, None)
        return
    previous, count = failed.get(key, ("", 0))
    failed[key] = (signature, count + 1 if previous == signature else 1)


def advance_problem(plan: Any, steps: list[str], completed: int, *, new_work: bool) -> str | None:
    """완료 단계 수를 completed로 올려도 되는지 본다. 안 되면 이유. 계획을 고쳐 써도 끝낸 앞 단계까지만 이어받는다."""
    base = 0
    if plan is not None:
        for old, new in zip(plan.steps[: plan.completed], steps, strict=False):
            if old != new:
                break
            base += 1
    if completed <= base:
        return None
    if completed > base + 1:
        return f"완료 표시는 한 번에 한 단계씩만 합니다(지금 인정되는 완료 {base}개, 요청 {completed}개)."
    if not new_work:
        return "마지막 완료 표시 뒤에 성공한 도구 실행이 없습니다. 이 단계의 일을 먼저 하세요."
    return None


def enforcing(raw: dict[str, Any]) -> bool:
    return (raw.get("plan") or {}).get("enforce_steps") is True


def nudge_open_steps(kernel: Any, run: Any, text: str) -> bool:
    """이번 실행에서 계획을 다뤘는데 남은 단계가 있으면 최종 답을 한 번 되돌린다(True면 한 번 더 부른다)."""
    if not enforcing(kernel._config.raw) or run.plan_first_answer is not None or not run.plan_touched:
        return False
    plan = kernel._session.plan
    if plan is None or not plan.remaining or ends_with_question(text):
        return False
    spent = kernel._spent_today()
    if getattr(kernel._approver, "stop_requested", False) is True or kernel._limits.hit(run) is not None \
            or (spent is not None and spent >= kernel._config.daily_usd):
        return False
    run.plan_first_answer = text
    kernel._session.conversation.append({"role": "user", "content": (
        f"{NOTICE_HEAD} 계획에 남은 단계가 있습니다: {' → '.join(plan.remaining)}\n"
        "남은 단계를 지금 하고 단계마다 plan_set의 completed_steps를 하나씩 올리세요. "
        "하지 않을 단계는 답에 이유를 적으세요.")})
    kernel._observer.record_event(run.run_id, "plan_steps_nudge", f"remaining={len(plan.remaining)}")
    return True
