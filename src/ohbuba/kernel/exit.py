"""출구 함수. 모든 응답은 이 모듈의 finish()로만 나간다.

sink.deliver()를 부르는 곳은 이 파일 하나뿐이다(tests/test_exit_static.py가 지킨다).
반복 방지나 오류 처리 같은 다른 장치도 이 출구를 우회해 답을 내보낼 수 없다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol

from ohbuba.errors import OhbubaError
from ohbuba.kernel.supervisor_hooks import compose_stop_message
from ohbuba.safety.secrets import redact

AUTO_SUMMARY_TITLE = "자동 처리 요약(카드 없이 한 일)"  # A2 6.5: 커널이 답 아래에 붙이고 웹 화면이 접힌 표로 바꾼다

START_LINE = "받았습니다. 작업을 시작합니다"  # 작업 시작 때 보이는 기본 줄(게이트웨이의 진행 줄과 "답변 먼저" 줄이 함께 쓴다)

Outcome = Literal["answer", "time_limit", "error", "paused"]
PATCH_PREVIEW_LINES = 120


@dataclass(frozen=True)
class StatusInfo:
    run_id: int
    calls: int
    run_seconds: float
    last_input_tokens: int | None
    slow_call: bool
    goal: str | None = None
    decisions: tuple[str, ...] = ()  # 최근 3개
    remaining_steps: tuple[str, ...] = ()
    instructions: tuple[str, ...] = ()
    pending_instructions: tuple[str, ...] = ()  # "#번호 내용"
    warnings: tuple[str, ...] = ()
    spend_usd: float | None = None
    daily_cap_usd: float | None = None
    cap_unenforced: bool = False
    uncounted: int = 0  # 오늘 합계에 들어가지 못한 호출 수(알 수 없음 + 이번 실행의 기록 실패)
    failed_attempts: int = 0  # 오늘 실패한 시도 수(/상태에만 보인다)
    supervisor_usd: float = 0.0  # 오늘 비용 중 감독관(계획 검토) 몫(/상태에만 보인다)
    test_command: str | None = None  # 자동 감지해 승인된 완료 검사 테스트 명령(`/지시 테스트`로 바꿀 수 있음)
    requirements: tuple[dict[str, str | int], ...] = ()
    plan_status: str = "open"


@dataclass(frozen=True)
class PatchInfo:
    text: str
    files: int
    location: str  # 사용자에게 알릴 패치 파일 위치(작업 공간 기준)
    binary: bool = False  # 패치에 이진 파일 변경이 들어 있음
    binary_only: bool = False  # 패치의 변경이 모두 이진 파일
    original: str = ""  # 원본이 바뀌었거나 바뀌었을 수 있을 때 패치 앞에 붙일 글(kernel/original_watch.py)


@dataclass(frozen=True)
class Response:
    outcome: Outcome
    text: str
    status: str
    files: tuple[dict[str, str], ...] = ()  # 이번 실행의 결과 파일: {"path": 작업 공간 기준 경로, "kind": text|binary|byproduct}
    footer: dict[str, Any] | None = None  # 답 아래 한 줄(유형·확인 상태·노하우 수·평가). 대화 문맥에는 넣지 않는다


class Sink(Protocol):
    def deliver(self, response: Response) -> None: ...


def uncounted_note(count: int) -> str:
    """상태 줄, /상태, 웹 설정 패널이 같은 문구를 쓴다. 0이면 빈 문자열(아무것도 붙이지 않음)."""
    return f"미집계 {count}회(한도 집계가 적게 나올 수 있음)" if count else ""


def format_status(info: StatusInfo) -> str:
    """화면에만 보이는 상태 줄. 토큰에는 들어가지 않는다."""
    head = [f"호출 {info.calls}회", f"{info.run_seconds:.1f}초"]
    if info.last_input_tokens is not None:
        head.append(f"직전 입력 {info.last_input_tokens:,}토큰")
    if info.slow_call:
        head.append("느린 응답")
    if info.cap_unenforced:
        head.append("상한 미적용")
    elif info.spend_usd is not None and info.daily_cap_usd is not None:
        head.append(f"오늘 환산 ${info.spend_usd:.2f} / 상한 ${info.daily_cap_usd:.2f}")
        if info.uncounted:
            head.append(uncounted_note(info.uncounted))
    lines = ["── " + " · ".join(head)]
    if info.goal:
        lines.append(f"   목표: {info.goal}")
    if info.decisions:
        lines.append("   결정: " + " / ".join(info.decisions))
    if info.remaining_steps:
        lines.append("   남은 단계: " + " → ".join(info.remaining_steps))
    if info.requirements:
        req_summary = " / ".join(f"#{r['id']}[{r['status']}] {r['text']}" for r in info.requirements)
        lines.append(f"   요구사항({info.plan_status}): {req_summary}")
    if info.instructions:
        lines.append("   지시: " + " / ".join(info.instructions))
    if info.test_command:
        lines.append(f"   테스트 명령(자동 감지): {info.test_command} — /지시 테스트 tests/파일.py 로 바꿀 수 있음")
    if info.pending_instructions:
        lines.append("   미확인 지시: " + " / ".join(info.pending_instructions)
                     + "  (확정: /지시 확정 번호, 버리기: /지시 취소 번호)")
    if info.warnings:
        lines.append("   주의: " + " / ".join(info.warnings))
    return "\n".join(lines)


def format_status_command(info: StatusInfo) -> str:
    """/상태 전용. 상태 줄에 '실패한 시도 N회(오늘)'를 더한다(0이면 생략). 답 끝 상태 줄과 설정 패널에는 없다."""
    text = format_status(info)
    if info.supervisor_usd > 0:
        text += f"\n   감독관(계획 검토) 환산 ${info.supervisor_usd:.4f}(오늘, 위 합계에 포함)"
    return text + f"\n   실패한 시도 {info.failed_attempts}회(오늘)" if info.failed_attempts else text


def _patch_section(patch: PatchInfo) -> str:
    lines = patch.text.rstrip("\n").split("\n")
    shown = lines[:PATCH_PREVIEW_LINES]
    more = (
        f"\n…(패치 {len(lines)}줄 중 {PATCH_PREVIEW_LINES}줄만 보임, 전체는 패치 파일에 있음)"
        if len(lines) > PATCH_PREVIEW_LINES
        else ""
    )
    untouched = "" if patch.original else "원본에는 아무것도 바뀌지 않았습니다. "
    warning = f"\n\n{patch.original}" if patch.original else ""
    if patch.binary_only:
        guide = (f"{untouched}이 변경은 이진 파일뿐이라 패치로는 옮길 수 없습니다. "
                 "아래 '만든 파일' 목록의 파일을 그대로 내보내야 합니다.")
    elif patch.binary:
        guide = (f"{untouched}검토한 뒤 글자 파일만 합치려면 프로젝트 폴더에서 "
                 f"`git apply {patch.location}`를 실행하세요. 이진 파일은 이 방법으로 옮겨지지 않습니다.")
    else:
        guide = (f"{untouched}검토한 뒤 합치려면 프로젝트 폴더에서 "
                 f"`git apply {patch.location}`를 실행하세요.")
    return (
        f"{warning}\n\n변경 패치(파일 {patch.files}개), 패치 파일: {patch.location}\n"
        f"{guide}\n"
        f"```diff\n{chr(10).join(shown)}{more}\n```"
    )


def format_result_files(files: tuple[dict[str, str], ...], location: str) -> str:
    """답 끝의 결과 파일 안내 한 줄(과 이진 파일·부산물 구분)."""
    results = [f["path"] for f in files if f["kind"] != "byproduct"]
    binary = [f["path"] for f in files if f["kind"] == "binary"]
    byproducts = [f["path"] for f in files if f["kind"] == "byproduct"]
    lines = []
    if results:
        lines.append(f"만든 파일: {', '.join(results)} / 위치: {location}")
    if binary:
        lines.append(f"파일 그대로 내보내기 필요(패치로는 옮길 수 없는 이진 파일): {', '.join(binary)}")
    if byproducts:
        lines.append(f"부산물(컴파일 등으로 생긴 파일): {', '.join(byproducts)}")
    return "\n".join(lines)


RECEIPT_LEAD = "이번 작업에서 실제로 한 일: "


@dataclass
class Receipt:
    """이번 요청에서 실제로 실행된 도구의 결과를 코드가 센 것(2F-4 D1). 모델의 문장은 읽지 않는다."""

    writes_ok: int = 0  # 파일 쓰기 도구(writes_files, 셸 제외)
    writes_failed: int = 0
    commands_ok: int = 0  # 셸 명령(shell_run)
    commands_failed: int = 0
    commands_timed_out: int = 0  # commands_failed 가운데 시간 초과(실제 변경 여부는 알 수 없음)
    others_ok: int = 0  # 그 밖의 도구(2F-8 R1): 읽기·내부·쓰기·명령이 아닌 모든 도구(기억, 예약, 밖으로 나가는 도구, 사용자 도구 등)
    others_failed: int = 0
    promised_only: bool = False  # 재촉 뒤에도 도구 없이 끝난 턴(D2)
    failed_calls: int = 0  # 실패했거나 거절된 도구 호출(읽기·인자 오류·사용자가 거절한 카드 포함). 영수증 문장에는 세지 않고, 꼬리표를 유지할지만 정한다


def format_receipt(receipt: Receipt) -> str:
    """영수증 한 줄. 개수와 성공·실패만 쓴다(경로, 명령 내용, 인자, 오류 원문은 넣지 않는다)."""
    if receipt.promised_only:
        return RECEIPT_LEAD + "실행하지 않음(약속만 하고 끝남)"
    parts = []
    writes = receipt.writes_ok + receipt.writes_failed
    commands = receipt.commands_ok + receipt.commands_failed
    others = receipt.others_ok + receipt.others_failed
    if writes:
        parts.append(f"파일 변경 {writes}회(성공 {receipt.writes_ok}, 실패 {receipt.writes_failed})")
    if commands:
        parts.append(f"명령 {commands}회(성공 {receipt.commands_ok}, 실패 {receipt.commands_failed})")
    if others:
        parts.append(f"그 밖의 도구 {others}회(성공 {receipt.others_ok}, 실패 {receipt.others_failed})")
    if commands and receipt.commands_timed_out:
        parts.append(f"시간 초과 {receipt.commands_timed_out}회(실제 변경 여부는 알 수 없음)")
    if not parts:  # 읽기·내부 도구만 돌았을 때만. 셸도 파일을 바꿀 수 있어 명령이 돌았으면 "변경 없음"이라 하지 않는다
        parts.append("파일 변경 없음")
    return RECEIPT_LEAD + ", ".join(parts)


def receipt_line(receipt: Receipt, *, stopped: bool = False) -> str | None:
    """답 끝에 붙일 영수증 꼬리표. 읽기만 한 깨끗한 턴에는 None.

    파일을 바꾸거나 명령을 실행했으면(그 밖의 도구 포함) 붙인다. 읽기만 했더라도 실패했거나 거절된 호출이 있었거나, 예산·시간 등으로
    멈춘 턴(stopped)이거나, 약속만 하고 끝난 턴이면 정직하게 보이기 위해 유지한다. 위험 단계 read의 도구는 영수증에 세지 않는다."""
    counted = (receipt.writes_ok + receipt.writes_failed + receipt.commands_ok + receipt.commands_failed
               + receipt.others_ok + receipt.others_failed)
    if counted or receipt.failed_calls or stopped or receipt.promised_only:
        return format_receipt(receipt)
    return None


UNVERIFIED_NOTE = "(도구 없이 답함: 근거 미확인)"  # 이번 턴에 도구를 하나도 쓰지 않았을 때만
FAILED_CHECK_LABEL = "검사 실패"
FAILED_CHECK_NOTE = "아래 답은 완료 검사를 통과하지 못했습니다. 검증되지 않았으니 근거로 쓰지 마세요."
TOOLS_UNVERIFIED_NOTE = "(도구 출력은 인용 검증 대상이 아님)"  # 도구는 썼지만 읽은 산출물(파일, 열어 본 페이지)이 없을 때


def finish(
    sink: Sink,
    outcome: Outcome,
    status: StatusInfo,
    *,
    text: str | None = None,
    error: OhbubaError | None = None,
    limit_min: float | None = None,
    patch: PatchInfo | None = None,
    patch_error: str | None = None,
    checks_cleared: bool = True,
    unverified: bool = False,
    tools_used: bool = False,
    failed_check: str | None = None,
    unchecked_answer: str | None = None,
    memory_notes: tuple[str, ...] = (),
    receipt: str | None = None,
    files: tuple[dict[str, str], ...] = (),
    unverified_notes: tuple[str, ...] = (),
    files_location: str = "작업 복사본",
    stop_report: str | None = None,
    footer: dict[str, Any] | None = None,
) -> Response | None:
    """응답을 조립해 내보내고 상태 줄을 갱신한다. 이 함수만 sink.deliver를 부른다.

    답(outcome="answer")은 완료 검사를 통과했다는 표시가 있어야 나간다.
    표시가 없으면 아무것도 내보내지 않는다.
    """
    if outcome == "answer" and not checks_cleared:
        return None
    if outcome == "answer":
        body = text or ""
        if unverified:
            body += "\n\n" + (TOOLS_UNVERIFIED_NOTE if tools_used else UNVERIFIED_NOTE)
    elif outcome == "paused":
        body = text or "작업을 일시 정지했습니다. `/재개`로 이어 갈 수 있습니다."
    elif outcome == "time_limit":
        body = (
            f"실행 시간 상한({limit_min:g}분)에 닿아 코드가 실행을 멈췄습니다. "
            f"기록: run #{status.run_id}.\n"
            "지금까지 만든 파일은 아래 목록에서 받을 수 있습니다. 이어서 하려면 \"이어서 해줘\"라고 보내세요."
        )
        if text:  # 한도 재검토가 정한 멈춘 이유(반복 중, 연장 횟수 소진 등)
            body = f"{text}\n기록: run #{status.run_id}. 요청을 더 작게 나누어 다시 시키거나 설정의 유예 수준을 조정하세요."
    else:
        body = error.format() if error is not None else "오류: 알 수 없는 오류"
        if failed_check is not None:
            # 완료 검사에 막힌 답도 숨기지 않는다. 표시는 모델이 아니라 이 코드가 붙인다.
            body += f"\n\n{FAILED_CHECK_LABEL}: {failed_check}\n{FAILED_CHECK_NOTE}"
            if unchecked_answer and unchecked_answer.strip():
                body += f"\n--- 모델의 답(검증되지 않음) ---\n{unchecked_answer.strip()}\n--- 끝 ---"
    body = compose_stop_message(stop_report, body, outcome)  # 정지 메시지는 한 곳(compose_stop_message)에서 잇는다
    if unverified_notes and outcome in ("answer", "time_limit", "paused"):  # 만든 파일을 보고 코드가 정한 "확인하지 못한 것"(모델이 빼먹지 못한다)
        body += "\n\n확인하지 못한 것\n" + "\n".join("- " + n for n in unverified_notes)
    if receipt:  # 코드가 센 영수증(D1): 답 바로 아래에 붙고, 모델의 대화 기록에는 들어가지 않는다
        body += "\n\n" + receipt
    if memory_notes:  # 기억의 저장·수정·삭제와 설정 변경은 모델이 숨길 수 없게 이 함수가 붙인다
        body += "\n\n" + "\n".join(memory_notes)
    if files:
        body += "\n\n" + format_result_files(files, files_location)
    if patch is not None:
        body += _patch_section(patch)
    elif patch_error:
        body += f"\n\n패치를 만들지 못했습니다: {patch_error}"
    response = Response(outcome=outcome, text=redact(body), status=redact(format_status(status)), files=tuple(files), footer=footer)
    sink.deliver(response)
    return response
