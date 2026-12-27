"""예약 실행 5단계 (다) 규칙(설계서 "조건" 절의 A).

1. 도중에 질문이 생기면 추측을 적고 진행하고, 되돌리기 어려운 일이면 멈추고 기록한다.
2. 입력 형식이 다르거나 필수 칸이 비면 되돌릴 수 있는 일이어도 원본을 덮어쓰지 않고 "확인 필요" 초안으로 저장한다.
3. 값 급변 때 멈춤은 예약마다 선택(stop_on_spike), 기본값 끔(False).
4. 멈춘 예약 이어하기: 권한은 예약 범위 그대로(절대 넓히지 않음), 저장된 자료/새로 조회 선택, 예산은 남은 금액 + 사용자가 더한 금액만.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ohbuba.schedule.store import Schedule, write_private

DRAFT_STATUS_NEEDS_REVIEW = "확인 필요"
DEFAULT_SPIKE_RATIO = 10.0


@dataclass(frozen=True)
class ScheduledQuestionDecision:
    action: str  # "proceed_with_guess" | "stop_and_record"
    question: str
    guess: str
    reason: str


def decide_scheduled_question(
    question: str,
    *,
    reversible: bool,
    guess: str = "",
) -> ScheduledQuestionDecision:
    """예약 실행 도중 질문이 생겼을 때 진행(추측 기록)할지 멈추고 기록할지 판정한다."""
    q = " ".join(str(question or "").split())
    g = " ".join(str(guess or "").split())
    if reversible:
        note = g or "가장 안전한 기본값으로 추측해 진행"
        return ScheduledQuestionDecision(
            action="proceed_with_guess",
            question=q,
            guess=note,
            reason=f"되돌릴 수 있는 작업이므로 추측({note})을 기록하고 진행합니다.",
        )
    return ScheduledQuestionDecision(
        action="stop_and_record",
        question=q,
        guess=g,
        reason="되돌리기 어려운 작업에 확인이 필요한 질문이 생겨 멈추고 기록합니다.",
    )


@dataclass(frozen=True)
class InputValidationResult:
    ok: bool
    reasons: tuple[str, ...]


def validate_scheduled_input(
    data: Any,
    *,
    required_fields: Sequence[str] = (),
    expected_types: Mapping[str, type | tuple[type, ...]] | None = None,
) -> InputValidationResult:
    """예약 입력의 형식과 필수 칸을 검사한다."""
    reasons: list[str] = []
    if not isinstance(data, Mapping):
        return InputValidationResult(ok=False, reasons=("입력 형식이 올바르지 않습니다(매핑/객체 형식이어야 함).",))
    for field in required_fields:
        if field not in data:
            reasons.append(f"필수 칸 '{field}'이(가) 없습니다.")
            continue
        val = data[field]
        if val is None or (isinstance(val, str) and not val.strip()) or (isinstance(val, (list, dict, tuple, set)) and len(val) == 0):
            reasons.append(f"필수 칸 '{field}'이(가) 비어 있습니다.")
    for field, want in (expected_types or {}).items():
        if field in data and data[field] is not None:
            val = data[field]
            if isinstance(val, bool) and want is not bool and not (isinstance(want, tuple) and bool in want):
                reasons.append(f"칸 '{field}'의 형식이 다릅니다(기대: {want}).")
            elif not isinstance(val, want):
                reasons.append(f"칸 '{field}'의 형식이 다릅니다(기대: {want}, 실제: {type(val).__name__}).")
    return InputValidationResult(ok=len(reasons) == 0, reasons=tuple(reasons))


def save_needs_review_draft(
    ohbuba_home: Path,
    schedule_id: str,
    run_id: str,
    content: Any,
    *,
    reasons: Sequence[str],
    target_path: str = "",
    now: float | None = None,
) -> Path:
    """원본을 덮어쓰지 않고 '확인 필요' 초안으로 저장한다."""
    draft_dir = Path(ohbuba_home) / "schedules" / "drafts" / str(schedule_id)
    safe_run = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(run_id)) or secrets.token_hex(4)
    draft_path = draft_dir / f"{safe_run}.json"
    payload = {
        "status": DRAFT_STATUS_NEEDS_REVIEW,
        "schedule_id": str(schedule_id),
        "run_id": str(run_id),
        "target_path": str(target_path),
        "reasons": list(reasons),
        "content": content,
        "created_at": float(now if now is not None else time.time()),
    }
    write_private(draft_path, json.dumps(payload, ensure_ascii=False, indent=2))
    return draft_path


@dataclass(frozen=True)
class SpikeCheck:
    spiked: bool
    ratio: float
    reason: str


def detect_value_spike(
    prev_value: float,
    curr_value: float,
    *,
    enabled: bool = False,
    threshold_ratio: float = DEFAULT_SPIKE_RATIO,
) -> SpikeCheck:
    """예약 실행 중 값 급변으로 멈출지 판정한다. 기본(enabled=False)은 항상 멈추지 않는다."""
    if not enabled:
        return SpikeCheck(spiked=False, ratio=1.0, reason="값 급변 멈춤 꺼짐(예약 기본값)")
    if threshold_ratio <= 1.0:
        threshold_ratio = DEFAULT_SPIKE_RATIO
    prev_f = float(prev_value)
    curr_f = float(curr_value)
    if prev_f == 0.0:
        if curr_f == 0.0:
            return SpikeCheck(spiked=False, ratio=1.0, reason="")
        return SpikeCheck(spiked=True, ratio=float("inf"), reason=f"값이 0에서 {curr_f:g}(으)로 급변했습니다.")
    if curr_f == 0.0:
        return SpikeCheck(spiked=True, ratio=float("inf"), reason=f"값이 {prev_f:g}에서 0(으)로 급변했습니다.")
    if (prev_f > 0) != (curr_f > 0):
        return SpikeCheck(spiked=True, ratio=float("inf"), reason=f"값의 부호가 {prev_f:g}에서 {curr_f:g}(으)로 급변했습니다.")
    ratio = max(abs(curr_f / prev_f), abs(prev_f / curr_f))
    if ratio >= threshold_ratio:
        return SpikeCheck(
            spiked=True,
            ratio=ratio,
            reason=f"값이 {prev_f:g}에서 {curr_f:g}(으)로 {ratio:.1f}배 급변해 멈춥니다(기준 {threshold_ratio:g}배).",
        )
    return SpikeCheck(spiked=False, ratio=ratio, reason="")


@dataclass(frozen=True)
class ResumePlan:
    schedule_id: str
    parent_run_id: str
    data_mode: str  # "saved" | "refresh"
    allowed_scope: frozenset[str]
    allowed_skills: frozenset[str]
    allowed_tools: frozenset[str]
    memory_mode: str
    budget_usd: float
    remaining_budget_usd: float
    extra_budget_usd: float
    resume_prompt: str


def build_resume_plan(
    sched: Schedule,
    stopped_run: Mapping[str, Any],
    *,
    data_mode: str = "saved",
    extra_budget_usd: float = 0.0,
    requested_scope: Iterable[str] | None = None,
) -> ResumePlan:
    """멈춘 예약을 이어 하기 위한 실행 계획을 만든다.

    - 권한: 예약의 approval_scope를 그대로 쓰며, stopped_run의 허용 범위보다 넓어지지 않는다.
      requested_scope가 더 넓은 권한을 요구해도 예약 범위 밖은 절대 허용하지 않는다.
    - 예산: 멈춘 실행의 남은 금액 + 사용자가 명시적으로 더한 금액(>=0)만 쓴다.
    - 자료: 'saved'(저장된 자료로 이어 가기) 또는 'refresh'(새로 조회).
    """
    mode = "refresh" if data_mode == "refresh" else "saved"
    sched_scope = frozenset(sched.approval_scope or ("read",))
    prior_raw = stopped_run.get("approval_scope")
    prior_scope = frozenset(prior_raw) if isinstance(prior_raw, (list, tuple, set, frozenset)) and prior_raw else sched_scope
    effective_scope = sched_scope & prior_scope
    if requested_scope is not None:
        effective_scope = effective_scope & frozenset(requested_scope)
    if not effective_scope and "read" in sched_scope:
        effective_scope = frozenset({"read"})

    orig_allowance = float(stopped_run.get("cost_allowance_usd") or (sched.limits or {}).get("max_cost_usd", 1.0) or 0.0)
    spent = max(0.0, float(stopped_run.get("cost_usd") or 0.0))
    remaining = max(0.0, round(orig_allowance - spent, 6))
    added = max(0.0, float(extra_budget_usd or 0.0))
    total_budget = round(remaining + added, 6)

    prior_result = str(stopped_run.get("result") or "").strip()
    if mode == "saved" and prior_result:
        resume_prompt = (
            f"{sched.prompt}\n\n"
            f"[이어하기 안내: 저장된 이전 결과로 이어서 진행하세요]\n{prior_result[:2000]}"
        )
    else:
        resume_prompt = (
            f"{sched.prompt}\n\n"
            "[이어하기 안내: 자료를 새로 조회해 이어서 진행하세요]"
        )

    return ResumePlan(
        schedule_id=sched.id,
        parent_run_id=str(stopped_run.get("run_id") or ""),
        data_mode=mode,
        allowed_scope=effective_scope,
        allowed_skills=frozenset(sched.skills or ()),
        allowed_tools=frozenset(getattr(sched, "tools", None) or ()),
        memory_mode=sched.memory,
        budget_usd=total_budget,
        remaining_budget_usd=remaining,
        extra_budget_usd=added,
        resume_prompt=resume_prompt,
    )
