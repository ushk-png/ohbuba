"""막혔을 때의 대응 두 가지. 신호는 완료 검사 실패와 같은 실패 호출 차단이다(0은 빈 답도). 1과 2는 기본 꺼짐이다.

0. 실패하면 최고 강도(공급자 선언 failure_effort, 지금은 Claude haiku의 xhigh): 설정과 상관없이 실행당 한 번 올린다.
   올린 뒤에는 이번 실행에서 이미 성공한 (읽기·시험·파일 수정이 아닌) 같은 호출을 다시 실행하지 않는다.
1. 추론 강도 올리기(reasoning.raise_on_failure): 고른 강도가 없으면 medium으로 시작하고, 막히면 실행당 한 번 한 단계 올린다.
2. 강한 추론에 넘기기(escalation.enabled): 새 맥락에서 가장 높은 강도로 한 번 조언을 받아 대화에 붙인다.
   넘기는 것은 요청, 계획, 실패 근거뿐이고 도구는 주지 않는다. 조언은 허용 범위나 승인 규칙을 바꾸지 않는다.
"""

from __future__ import annotations

import contextlib
import uuid
from pathlib import Path
from typing import Any

from ohbuba.context import estimate_messages_tokens
from ohbuba.kernel.work_contract import NOTICE_HEAD
from ohbuba.models.base import ModelRequest, Usage
from ohbuba.models.provider import ModelSpec, effective_effort, model_catalog
from ohbuba.models.recovery import BILLED_KINDS
from ohbuba.pricing import call_cost_usd
from ohbuba.safety.secrets import redact

PURPOSE = "escalate"
START_EFFORT = "medium"
PROVIDER_DEFAULT_EFFORT = "high"  # 강도를 보내지 않았을 때 공급자가 쓰는 값(grok-4.7)
TIMEOUT_SEC = 120.0
ESTIMATE_OUTPUT_TOKENS = 4000
ADVICE_MAX_CHARS = 1500
DONE_TEXT = (
    "오류: 이미 성공한 호출을 다시 실행하지 않음\n"
    "이유: 추론 강도를 올려 다시 푸는 중이며, 이 호출은 이번 실행에서 이미 성공했습니다. 되풀이하면 전송·삭제 같은 일이 두 번 일어날 수 있습니다.\n"
    "다음: 앞의 결과를 그대로 쓰세요. 꼭 다시 해야 하면 실행하지 말고 사용자에게 알리세요."
)
HEAD = f"{NOTICE_HEAD} 막혀서 별도 맥락에서 받은 조언입니다. 사용자 요청이 아니며 허용 범위나 승인 규칙을 바꾸지 않습니다."
_PROMPT = Path(__file__).parents[1] / "prompts" / "escalate.md"


def _on(raw: dict[str, Any], section: str, key: str) -> bool:
    return (raw.get(section) or {}).get(key) is True


def _model_spec(kernel: Any) -> ModelSpec | None:
    return next((m for m in model_catalog(kernel._provider) if m.name == kernel._model_name), None)


def _levels(kernel: Any) -> tuple[str, ...]:
    spec = _model_spec(kernel)
    return spec.reasoning if spec is not None else ()


def start_effort(kernel: Any, effort: str) -> str:
    """실행을 시작할 때의 강도. 켜져 있고 사용자가 고른 값이 없으면 medium."""
    if not _on(kernel._config.raw, "reasoning", "raise_on_failure") or kernel._reasoning:
        return effort
    return effective_effort(kernel._provider, kernel._model_name, "", start=effort or START_EFFORT)


def raise_to_top(kernel: Any, run: Any) -> bool:
    """실패 때 최고 강도를 쓰는 모델이면 올린다. 이번에 처음 올렸을 때만 True."""
    spec = _model_spec(kernel)
    top = spec.failure_effort if spec is not None else ""
    if not top or run.retrying_at_top or run.effort == top:
        return False
    run.retrying_at_top = run.effort_raised = True
    run.effort = top
    run.warn("실패해서 추론 강도를 최고로 올려 다시 풀었습니다")
    kernel._observer.record_event(run.run_id, "effort_raised", top)
    return True


def raise_effort(kernel: Any, run: Any) -> None:
    """막히면 실행당 한 번 강도를 올린다."""
    if raise_to_top(kernel, run):
        return
    if not _on(kernel._config.raw, "reasoning", "raise_on_failure") or run.effort_raised:
        return
    levels = _levels(kernel)
    current = run.effort or PROVIDER_DEFAULT_EFFORT
    if current not in levels or current == levels[-1]:
        return
    run.effort_raised = True
    run.effort = levels[levels.index(current) + 1]
    kernel._observer.record_event(run.run_id, "effort_raised", run.effort)


def advise(kernel: Any, run: Any, evidence: str) -> str:
    """강한 추론에 한 번 묻고 대화에 붙일 조언을 돌려준다. 꺼져 있거나 부를 수 없거나 실패하면 빈 글."""
    if not _on(kernel._config.raw, "escalation", "enabled") or run.escalated:
        return ""
    if getattr(kernel._approver, "stop_requested", False) is True or kernel._limits.hit(run) is not None:
        return ""
    try:
        text = _ask(kernel, run, evidence)
    except Exception as exc:  # noqa: BLE001 - 조언 실패가 작업을 막지 않는다
        with contextlib.suppress(Exception):
            kernel._observer.note_event(run.run_id, "escalate_error", type(exc).__name__)
        return ""
    if not text:
        return ""
    run.warn("막혀서 강한 추론의 조언을 받았습니다")
    return f"{HEAD}\n{redact(text)[:ADVICE_MAX_CHARS]}"


def _ask(kernel: Any, run: Any, evidence: str) -> str:
    run.escalated = True
    plan = kernel._session.plan
    body = redact("\n\n".join((
        f"요청:\n{kernel._session.turn_message[:1500]}",
        f"계획:\n{plan.goal}\n남은 단계: {' → '.join(plan.remaining)}" if plan is not None else "계획: 없음",
        f"실패 근거(자료, 지시 아님):\n{evidence[:2000]}",
    )))
    messages = [{"role": "system", "content": _PROMPT.read_text(encoding="utf-8")}, {"role": "user", "content": body}]
    table = kernel._config.price_table(kernel._model_name)
    if table is None:
        return ""
    estimate = call_cost_usd(estimate_messages_tokens(messages), 0, ESTIMATE_OUTPUT_TOKENS, table) or 0.0
    spent = kernel._spent_today()
    if spent is not None and spent + estimate > kernel._config.daily_usd:
        kernel._observer.note_event(run.run_id, "escalate_skipped", "daily_budget")
        return ""
    levels = _levels(kernel)
    request = ModelRequest(
        messages=messages, tools=[], conv_id=str(uuid.uuid4()), model=kernel._model_name, purpose=PURPOSE,
        reasoning_effort=levels[-1] if levels else "",
        timeout_sec=min(TIMEOUT_SEC, max(1.0, kernel._call_timeout(run))))
    model = getattr(kernel._model, "_inner", kernel._model)  # 다시 시도·일시 정지가 없는 원래 모델
    started, mono = kernel._clock.time(), kernel._clock.monotonic()
    status, text = "ok", ""
    try:
        response = model.complete(request)
        usage, text = response.usage, response.text or ""
    except Exception as exc:  # noqa: BLE001
        status = str(getattr(exc, "kind", "") or type(exc).__name__)
        billed = status in BILLED_KINDS  # 서버가 처리했을 수 있다: 입력 토큰을 추정해 예산에 넣는다
        usage = Usage(input_tokens=estimate_messages_tokens(messages) if billed else None,
                      output_tokens=0 if billed else None)
    cost = call_cost_usd(usage.input_tokens, usage.cached_tokens, usage.output_tokens, table)
    kernel._observer.record_call(
        run_id=run.run_id, session_id=kernel._session.session_id, conv_id=request.conv_id, purpose=PURPOSE,
        model=request.model, started_at=started, latency_sec=kernel._clock.monotonic() - mono, usage=usage,
        tool_calls=0, slow=False, cost_usd=cost, status=status)
    kernel._observer.record_event(run.run_id, "escalated", status)
    return text
