"""결과 확인 기록(단일·네 방 적용 방안 Rev 1.4의 첫 단계).

코드가 틀렸다고 확인할 수 있는 것만 "실패"로 보는 판정을 실행 끝에 이벤트 하나(result_check)로 남긴다.
아직 아무 동작도 이 값을 쓰지 않는다: 화면, 답, 모델 입력, 승인은 그대로이고 모델을 부르지 않는다.
이벤트에는 상태와 까닭 코드만 남기고 글 원문은 남기지 않는다.
"""

from __future__ import annotations

import re
from typing import Any

from ohbuba.kernel import contract_hooks
from ohbuba.kernel.work_contract import ends_with_question
from ohbuba.supervisor import evidence_rules

EVENT = "result_check"
PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"

# "했다"는 말. 앞의 "안"·"못"은 하지 않았다는 말이라 뺀다("보내지 않았습니다"는 애초에 맞지 않는다)
_DONE_CLAIM = re.compile(
    r"(?<!안)(?<!못)(?<!안 )(?<!못 )(저장했|수정했|고쳤|만들었|생성했|삭제했|지웠|설치했|옮겼|보냈|추가했)(?:습니다|어요)")
_TOLD_FAILURE = re.compile(r"실패|못\s?[했하해]|않았|없습니다|없어요|오류|에러|거절")
# "파일 3개를 만들어"처럼 만들 파일 수가 분명한 요청만 센다
_FILE_COUNT = re.compile(r"파일\s*(\d{1,2})\s*개(?:를|을)?\s*(?:더\s*)?(?:만들|생성|작성)")


def claims_done(text: str) -> bool:
    return _DONE_CLAIM.search(text or "") is not None


def requested_files(request: str) -> int:
    """요청에 적힌 만들 파일 수. 분명하지 않으면 0."""
    found = _FILE_COUNT.findall(request or "")
    return int(found[0]) if len(found) == 1 else 0


def judge(*, stop: str, empty_answer: bool, text: str, request: str, promised_only: bool, blocked_repeat: bool,
          changed: bool, ran_commands: bool, written: int, last_call_failed: bool, evidence: tuple[str, ...],
          checks_passed: bool) -> tuple[str, tuple[str, ...]] | None:
    """(상태, 까닭 코드들). 볼 대상이 아니면 None.

    stop은 답으로 끝났으면 빈 글, 멈췄으면 그 실행 상태다. evidence는 근거 대조의 verdict들이다."""
    if stop:
        if stop in ("check_failed", "repeat_fail"):
            return FAIL, (stop,)
        return (FAIL, ("empty_answer",)) if empty_answer else None  # 한도, 공급자 오류, 중지는 대상이 아니다
    if ends_with_question(text):
        return None  # 사용자에게 되묻는 답
    reasons = []
    if promised_only:
        reasons.append("promised_only")
    if blocked_repeat:
        reasons.append("blocked_repeat")
    if claims_done(text) and not changed:
        reasons.append("claim_without_change")
    if last_call_failed and not _TOLD_FAILURE.search(text):
        reasons.append("unreported_failure")
    if evidence_rules.MISMATCH in evidence:
        reasons.append("evidence_mismatch")
    wanted = requested_files(request)
    if wanted and not ran_commands:  # 셸이 만든 파일은 세지 못하므로 명령이 돌았으면 보지 않는다
        if written < wanted:
            reasons.append("count_short")
    if reasons:
        return FAIL, tuple(reasons)
    counted = bool(wanted) and not ran_commands
    if checks_passed or counted or evidence_rules.CONFIRMED in evidence:
        return PASS, ()
    return UNKNOWN, ()


def record(kernel: Any, run: Any, ending: Any) -> None:
    """실행이 끝날 때 한 번. 여기서 난 오류는 작업에 영향을 주지 않는다."""
    try:
        if getattr(kernel._approver, "stop_requested", False) is True or kernel._audit.denied_after(0, run.run_id):
            return  # 사용자가 멈췄거나 거절한 일은 실패로 보지 않는다
        session = kernel._session
        answered = ending.outcome == "answer"
        root = session.workspace.primary

        def exists(path: str) -> bool:
            try:
                return (root / path).expanduser().exists()
            except (OSError, RuntimeError, ValueError):
                return False

        evidence = tuple(contract_hooks.evidence_checks(kernel, session.general_requirements).values())
        if answered and claims_done(ending.text or ""):  # "없습니다" 같은 답의 파일 이름까지 대조하면 맞는 답이 실패가 된다
            evidence += (evidence_rules.verdict(ending.text or "", session.records, exists),)
        found = judge(
            stop="" if answered else ending.run_status,
            empty_answer=getattr(ending.error, "what", "") == "모델이 빈 응답을 돌려줌",
            text=ending.text or "", request=session.turn_message, promised_only=run.receipt.promised_only,
            blocked_repeat=bool(kernel._observer.rows("events", run_id=run.run_id, kind="repeat_blocked")),
            changed=bool(run.executed_changes), ran_commands=bool(run.receipt.commands_ok),
            written=len(session.written_paths), last_call_failed=bool(run.fail_key), evidence=evidence,
            checks_passed=answered and bool(kernel._passed_checks))
        if found is not None and (found[0] != UNKNOWN or run.tools_used):  # 도구 없이 답만 한 실행은 볼 것이 없어 남기지 않는다
            kernel._observer.note_event(run.run_id, EVENT, f"{found[0]}|{','.join(found[1])}")
    except Exception as exc:  # noqa: BLE001 - 기록 때문에 작업이 멈추면 안 된다
        kernel._observer.note_event(run.run_id, "result_check_error", type(exc).__name__)
