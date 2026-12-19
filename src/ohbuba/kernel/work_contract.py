"""작업 계약(2F-13 §2-3): 요구사항 목록, 정지 보고(코드 생성·호출 0회), 완료 대조표, 되묻기 알림.

kernel/loop.py에는 호출 한 줄씩만 두고, 실제 규칙과 서식은 이 모듈에서 담당한다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

VALID_REQ_STATUSES = ("open", "done", "partial", "not_done")

DISCLAIMER_LINE = "모델 자체 보고입니다. 코드가 확인한 것이 아닙니다"

NOTICE_HEAD = "[시스템 알림]"  # 코드가 사용자 역할로 넣는 알림의 머리말(압축·재시도가 사용자 메시지로 세지 않는다)

SCOPE_NUDGE_TEXT = (
    f"{NOTICE_HEAD} 원래 요청에 포함된 남은 일은 묻지 말고 계속하세요. "
    "승인·비용·위험 때문에 멈춰야 하거나 정말 정보가 없을 때만 질문하세요"
)

_QUESTION_END_RE = re.compile(
    r"(\?|까요\.?$|할까요\.?$|드릴까요\.?$|진행할까요\.?$|계속할까요\.?$|어떨까요\.?$|원하시나요\.?$|괜찮을까요\.?$)$"
)


@dataclass(frozen=True)
class Requirement:
    """계획에 묶인 요구사항 한 줄."""

    id: int
    text: str
    status: str = "open"  # open / done / partial / not_done
    evidence: str = ""


def _parse_requirement_str(idx: int, raw: str) -> dict[str, Any]:
    s = raw.strip()
    if s.startswith("{"):
        import json
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    parts = [p.strip() for p in s.split("|", 3)]
    if len(parts) >= 2 and parts[0].isdigit():
        return {
            "id": int(parts[0]),
            "text": parts[1],
            "status": parts[2] if len(parts) >= 3 and parts[2] else "open",
            "evidence": parts[3] if len(parts) >= 4 else "",
        }
    return {"id": idx, "text": s, "status": "open", "evidence": ""}


def parse_requirements(raw: Any) -> tuple[Requirement, ...]:
    """plan_set 입력의 requirements 목록을 검증·정규화한다(문자열 '번호 | 문장 | 상태 | 근거' 또는 객체)."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError("requirements는 목록이어야 합니다.")
    out: list[Requirement] = []
    for idx, item in enumerate(raw, start=1):
        if isinstance(item, str):
            item = _parse_requirement_str(idx, item)
        if not isinstance(item, dict):
            raise ValueError(f"requirements[{idx}]는 문자열 또는 객체여야 합니다.")
        rid = item.get("id", idx)
        if isinstance(rid, bool) or not isinstance(rid, int) or rid < 1:
            raise ValueError(f"requirements[{idx}].id는 1 이상의 정수여야 합니다.")
        text = str(item.get("text", "")).strip().replace("\n", " ")[:200]
        if not text:
            raise ValueError(f"requirements[{idx}].text는 비어 있을 수 없습니다.")
        status = str(item.get("status", "open")).strip().lower() or "open"
        if status not in VALID_REQ_STATUSES:
            raise ValueError(f"requirements[{idx}].status는 {VALID_REQ_STATUSES} 중 하나여야 합니다.")
        evidence = str(item.get("evidence", "")).strip().replace("\n", " ")[:200]
        out.append(Requirement(id=rid, text=text, status=status, evidence=evidence))
    return tuple(out)


def open_requirements_count(requirements: tuple[Requirement, ...]) -> int:
    return sum(1 for r in requirements if r.status == "open")


def open_requirements_notice(count: int) -> str:
    return f"{NOTICE_HEAD} 요구사항 {count}개가 상태 미표시입니다. 상태를 정하거나 못 한 이유를 적으세요"


def _escape_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def format_requirements_table(
    requirements: tuple[Requirement, ...],
    *,
    include_disclaimer: bool = True,
    plan_grant_runs: int = 0,
) -> str:
    """코드가 만드는 요구사항 완료 대조표. 미완료·부분 완료 건수를 첫 줄에 적는다."""
    if not requirements:
        return ""
    not_done = sum(1 for r in requirements if r.status == "not_done")
    partial = sum(1 for r in requirements if r.status == "partial")
    open_n = sum(1 for r in requirements if r.status == "open")
    done_n = sum(1 for r in requirements if r.status == "done")
    lines: list[str] = [
        f"미완료 {not_done}개, 부분 완료 {partial}개 (완료 {done_n}개, 미표시 {open_n}개)"
    ]
    if include_disclaimer:
        lines.append(DISCLAIMER_LINE)
    lines.append("| 번호 | 요구사항 | 상태 | 근거 |")
    lines.append("| --- | --- | --- | --- |")
    for r in requirements:
        ev = _escape_cell(r.evidence) if r.evidence else "-"
        lines.append(f"| {r.id} | {_escape_cell(r.text)} | {r.status} | {ev} |")
    if plan_grant_runs > 0:
        lines.append(f"계획 단위 허용으로 실행한 명령: {plan_grant_runs}건")
    return "\n".join(lines)


def plan_final_status(requirements: tuple[Requirement, ...]) -> str:
    """요구사항 목록이 모두 done이면 done(계획 닫기), 아니면 partial."""
    if not requirements:
        return "open"
    return "done" if all(r.status == "done" for r in requirements) else "partial"


def format_stop_report(
    *,
    reason: str,
    tool_calls: int,
    changed_files: int,
    requirements: tuple[Requirement, ...] = (),
    remaining_steps: int = 0,
    pending_approvals: int = 0,
    longest_wait_sec: float = 0.0,
    plan_grant_runs: int = 0,
    how_to_continue: str = "이어서 하려면 `/계속` 또는 `이어서 해줘`라고 입력하세요.",
) -> str:
    """코드가 생성하는 정지 보고(모델 호출 0회). 명령 문자열·파일 내용·전체 경로를 넣지 않는다."""
    lines: list[str] = [
        "[정지 보고]",
        f"- 멈춘 이유: {reason}",
        f"- 한 일: 도구 호출 {tool_calls}회, 바꾼 파일 {changed_files}개",
    ]
    if plan_grant_runs > 0:
        lines.append(f"- 계획 단위 허용으로 실행한 명령: {plan_grant_runs}건")
    if requirements:
        done_n = sum(1 for r in requirements if r.status == "done")
        rem_n = len(requirements) - done_n
        lines.append(f"- 남은 일: 미완료·미표시 요구사항 {rem_n}개 (전체 {len(requirements)}개 중 완료 {done_n}개)")
        lines.append(format_requirements_table(requirements, include_disclaimer=True))
    elif remaining_steps > 0:
        lines.append(f"- 남은 일: 계획 단계 {remaining_steps}개 남음")
    else:
        lines.append("- 남은 일: 남은 계획 항목 없음")
    if pending_approvals > 0:
        wait_min = longest_wait_sec / 60.0
        lines.append(f"- 대기 중인 승인: {pending_approvals}건 (가장 오래 기다린 시간 {wait_min:.1f}분)")
    else:
        lines.append("- 대기 중인 승인: 0건")
    lines.append(f"- 이어 가는 방법: {how_to_continue}")
    return "\n".join(lines)


def ends_with_question(text: str) -> bool:
    """최종 답의 마지막 문단이 질문으로 끝나는지 판정한다."""
    stripped = (text or "").strip()
    if not stripped:
        return False
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", stripped) if p.strip()]
    if not paragraphs:
        return False
    last_para = paragraphs[-1].strip()
    last_line = last_para.splitlines()[-1].strip()
    if last_line.startswith(("```", "|", "#", "-")):
        return False
    return bool(_QUESTION_END_RE.search(last_line))


def should_scope_nudge(
    *,
    text: str,
    requirements: tuple[Requirement, ...],
    already_nudged: bool,
    pending_approvals: int,
    stopped_or_limited: bool,
    scheduled: bool,
) -> bool:
    """2F-13 §2-3 되묻기 알림 조건 판정."""
    if already_nudged or scheduled or stopped_or_limited or pending_approvals > 0:
        return False
    if open_requirements_count(requirements) <= 0:
        return False
    return ends_with_question(text)
