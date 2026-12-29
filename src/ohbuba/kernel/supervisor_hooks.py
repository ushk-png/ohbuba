"""감독 도입 1단계: 접점 정리(감독관 설계서 Rev 1.17 3절·12절 단계 1).

감독이 나중에 쓸 입구 네 개만 둔다. 감독 기능, 새 알림 종류, 설정 키, 모델 호출은 없다.
- get_run_state(run): 요구사항·계획 상태·한도 사용량의 읽기 전용 스냅샷
- inject_notice(run, kind, text): 대화에 시스템 알림을 덧붙이는 통로 하나
- request_stop(run, reason): 다음 안전한 지점(모델 호출 전 검사, 최종 답을 내보내기 전)에서 멈추게 하는 요청
- compact_now(run, reason): 크기 기준과 무관하게 압축
- compose_stop_message(stop_report, body, outcome): 정지 보고와 본문을 잇는 한 곳(exit.finish가 쓴다)

여기서 run은 커널(Kernel)이다. 세션·한도·압축기가 커널에 있고, 실행 상태(_RunState)는 커널의 현재 실행으로 찾는다.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from ohbuba.errors import OhbubaError
from ohbuba.kernel.work_contract import Requirement

NOTICE_KINDS = ("nudge", "seed", "open_notice",  # 기존 재촉, 시드 알림, 열린 항목 알림
                "meta_same_call", "meta_same_error", "meta_plan_stall", "meta_no_progress",
                "meta_compaction",  # 하네스 묶음 1-1a(kernel/meta_notice.py)
                "knowhow",  # 노하우 연결(kernel/knowhow_link.py)
                "meta_evidence", "failure_summary",  # 하네스 묶음 1-1b
                "checkpoint", "verify",  # 하네스 묶음 1-2차(kernel/checkpoint_hooks.py)
                "escalation",  # 막혔을 때의 조언(kernel/stuck.py)
                "intent_edit", "intent_check", "signal", "continuation",
                "prohibit", "gear")  # 사용자가 화면에서 뺀·합친 항목(kernel/intent_hooks.py)
LIMIT_KINDS = ("time", "cost", "steps")
STOP_STATUS = "supervisor_stop"  # 실행 상태 이름(runs.status). 사용자에게 보이는 문구가 아니다
STOP_NEXT = "이어서 하려면 `/재개` 또는 `이어서 해줘`라고 입력하세요."  # 정지 보고의 기존 이어 가기 문구와 같다


def _kernel(run: Any) -> Any:
    if run is None or not hasattr(run, "_session") or not hasattr(run, "_limits"):
        raise TypeError("run은 커널이어야 합니다")
    return run


def _reason(reason: Any) -> str:
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("이유는 비어 있지 않은 문자열이어야 합니다")
    return reason


@dataclass(frozen=True)
class LimitUsage:
    used: float | None
    limit: float | None


@dataclass(frozen=True)
class RunStateSnapshot:
    requirements: tuple[Requirement, ...]
    plan_status: str
    limits: Mapping[str, LimitUsage]


def get_run_state(run: Any) -> RunStateSnapshot:
    """요구사항·계획 상태·한도 사용량의 읽기 전용 스냅샷. 돌려준 값을 바꿔도 세션은 바뀌지 않는다."""
    kernel = _kernel(run)
    session = kernel._session
    requirements = tuple(Requirement(r.id, r.text, r.status, r.evidence) for r in session.general_requirements)
    current = getattr(kernel, "_run", None)
    limits: dict[str, LimitUsage] = {}
    for kind in LIMIT_KINDS:
        if current is None:
            limits[kind] = LimitUsage(None, kernel._limits.base(kind))
        else:
            limits[kind] = LimitUsage(float(kernel._limits.used(current, kind)), kernel._limits.limit(current, kind))
    return RunStateSnapshot(requirements, str(session.plan_status), MappingProxyType(limits))


def inject_notice(run: Any, kind: str, text: str) -> None:
    """대화에 시스템 알림 하나를 덧붙인다. 기존 알림과 같은 모양({"role": "user", "content": 글})이다."""
    kernel = _kernel(run)
    if kind not in NOTICE_KINDS:
        raise ValueError(f"모르는 알림 종류: {kind!r}")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("알림 글은 비어 있지 않은 문자열이어야 합니다")
    kernel._session.conversation.append({"role": "user", "content": text})


def request_stop(run: Any, reason: str) -> bool:
    """멈춤을 요청한다. 바로 끊지 않고 다음 안전한 지점에서 멈춘다. 이미 요청이 있으면 처음 이유를 두고 False."""
    kernel = _kernel(run)
    reason = _reason(reason)
    if getattr(kernel, "_run", None) is None:
        raise RuntimeError("진행 중인 실행이 없어 멈춤을 요청할 수 없습니다")
    if getattr(kernel, "_requested_stop", None) is not None:
        return False
    kernel._requested_stop = reason
    return True


def take_requested_stop(kernel: Any, run: Any) -> Any:
    """안전한 지점에서 부른다. 요청된 멈춤이 있으면 그 끝(_Ending), 없으면 None."""
    reason = getattr(kernel, "_requested_stop", None)
    if reason is None:
        return None
    kernel._requested_stop = None
    from ohbuba.kernel.loop import _Ending

    run.stop_reason_detail = reason
    kernel._observer.record_event(run.run_id, STOP_STATUS, "")
    return _Ending("error", STOP_STATUS, error=OhbubaError(reason, reason, STOP_NEXT))


def compact_now(run: Any, reason: str) -> bool:
    """크기 기준과 무관하게 지금 압축한다(자동 압축과 같은 _compact). 압축했으면 True."""
    kernel = _kernel(run)
    _reason(reason)
    current = getattr(kernel, "_run", None)
    if current is None:
        raise RuntimeError("진행 중인 실행이 없어 압축할 수 없습니다")
    session = kernel._session
    if not session.conversation:
        return False
    from ohbuba.kernel.compact import _State, effective_threshold

    compactor = kernel._compactor
    state = compactor._state
    if state.run_id != current.run_id:
        compactor._state = state = _State(run_id=current.run_id)
    size = session.last_input_tokens
    if size is None:
        size = compactor._estimate(kernel, session.conversation)
    threshold = effective_threshold(kernel._config.auto_compact_tokens, kernel._config.price_table(kernel._model_name))
    compactor._compact(kernel, current, max(1, int(size)), threshold)
    state.compacted_at, state.check_next = current.calls, True
    return True


def compose_stop_message(stop_report: str | None, body: str, outcome: str) -> str:
    """정지 보고가 있고 답이 아니면 보고를 본문 앞에 붙인다. 그 밖에는 본문 그대로."""
    if stop_report and outcome != "answer":
        return stop_report + "\n\n" + body
    return body
