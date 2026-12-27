"""작업 계약(2F-13 §2-3): 요구사항 목록, 정지 보고(코드 생성·호출 0회), 완료 대조표, 되묻기 알림.

kernel/loop.py에는 호출 한 줄씩만 두고, 실제 규칙과 서식은 이 모듈에서 담당한다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

VALID_REQ_STATUSES = ("open", "done", "partial", "not_done")
# 상태 칸의 한글 별칭(2F-24): 진행 중·대기 → open, 완료 → done
STATUS_ALIASES = {"진행 중": "open", "진행중": "open", "대기": "open", "대기 중": "open", "완료": "done",
                  "부분 완료": "partial", "부분완료": "partial", "미완료": "not_done", "미표시": "open"}
REQUIREMENT_EXAMPLE = '예: "1 | 로그인 화면 구현 | done | src/login.py" (상태는 open/done/partial/not_done)'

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
    type: int = 0  # 이해 기록의 유형 번호(kernel.intent.TYPES). 0 미정
    risk: int = 0  # 0 읽기, 1 되돌릴 수 있음, 2 되돌리기 어려움
    order: int = 0
    intent: bool = False  # 이해 기록에서 온 항목(대조표·재촉 등에서 뺀다)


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
        status = " ".join(str(item.get("status", "open")).split()).lower() or "open"
        status = STATUS_ALIASES.get(status, status)
        if status not in VALID_REQ_STATUSES:
            raise ValueError(f"requirements[{idx}].status는 {VALID_REQ_STATUSES} 중 하나여야 합니다. {REQUIREMENT_EXAMPLE}")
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
    checks: dict[int, str] | None = None,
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
    # checks: 완료 항목의 근거를 도구 기록과 맞춰 본 결과(번호 → 표시). 있을 때만 열을 더한다
    lines.append("| 번호 | 요구사항 | 상태 | 근거 |" + (" 대조 |" if checks else ""))
    lines.append("| --- | --- | --- | --- |" + (" --- |" if checks else ""))
    for r in requirements:
        ev = _escape_cell(r.evidence) if r.evidence else "-"
        row = f"| {r.id} | {_escape_cell(r.text)} | {r.status} | {ev} |"
        if checks:
            row += f" {checks.get(r.id, '-') if r.status == 'done' else '-'} |"
        lines.append(row)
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
    checks: dict[int, str] | None = None,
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
        lines.append(format_requirements_table(requirements, include_disclaimer=True, checks=checks))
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


# ---------------------------------------------------------------- 요청에서 제출물 뽑기(2F-20)
MAX_SEEDED = 12
MIN_SEEDED = 3  # 이보다 적으면 목록을 만들지 않는다(짧은 요청에는 대조표가 필요 없다)
_SUBMIT_RE = re.compile(r"([^.\n]+?)(?:을|를)\s*(?:모두\s*)?(?:제출|전달|납품)")
_COUNT_AT_LEAST_RE = re.compile(r"([가-힣A-Za-z][가-힣A-Za-z0-9 ]{1,20}?)\s*(\d+)\s*개\s*(?:이상|제시|이상을)")
_MIN_COUNT_RE = re.compile(r"최소\s*(\d+)\s*개(?:의)?\s*([가-힣A-Za-z][가-힣A-Za-z ]{1,16})")
INSTALLER_EXTS = (".dmg", ".pkg", ".msi", ".exe", ".appimage")
_SKIP_DIRS = {".git", "node_modules", ".build", "__pycache__", ".venv"}


def extract_deliverables(request: str) -> tuple[str, ...]:
    """요청 글에서 코드가 직접 읽을 수 있는 제출물·개수 요구를 뽑는다(모델 호출 없음). 확실한 형태만 뽑는다."""
    text = " ".join((request or "").split())
    out: list[str] = []

    def add(item: str) -> None:
        item = item.strip(" ,.:;")[:60]
        if item and item not in out:
            out.append(item)

    for m in _SUBMIT_RE.finditer(text):
        head = re.sub(r"^.*?(?:최종적으로|결과로|마지막으로)\s*", "", m.group(1))
        for part in re.split(r"[,，、]", head):
            part = re.sub(r"\s*(?:과|와|및)\s*$", "", part.strip())
            if 1 < len(part) <= 30:
                add(f"제출물: {part}")
    for m in _COUNT_AT_LEAST_RE.finditer(text):
        label = " ".join(m.group(1).split()[-2:])
        add(f"{label} {m.group(2)}개 이상")
    for m in _MIN_COUNT_RE.finditer(text):
        label = " ".join(m.group(2).split()[:2])
        add(f"{label} 최소 {m.group(1)}개")
    return tuple(out[:MAX_SEEDED]) if len(out) >= MIN_SEEDED else ()


def seeded_requirements(items: tuple[str, ...]) -> tuple[Requirement, ...]:
    return tuple(Requirement(id=i, text=t) for i, t in enumerate(items, start=1))


def seeded_notice(items: tuple[str, ...]) -> str:
    return (f"{NOTICE_HEAD} 요청에서 제출물·개수 요구 {len(items)}개를 뽑아 요구사항 목록으로 두었습니다: " + "; ".join(items)
            + ". 끝내기 전에 plan_set의 requirements로 항목마다 상태(done/partial/not_done)와 근거(파일 이름 등)를 적으세요. "
            "끝낼 때 코드가 완료 대조표를 답에 붙입니다")


def has_installer(root: Any) -> bool:
    """작업 폴더 아래(깊이 5까지)에 설치 파일(.dmg 등)이 있는가."""
    import os
    base = str(root)
    for dirpath, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        if dirpath[len(base):].count(os.sep) >= 5:
            dirs[:] = []
        if any(f.lower().endswith(INSTALLER_EXTS) for f in files):
            return True
    return False


def verify_file_claims(requirements: tuple[Requirement, ...], root: Any) -> tuple[Requirement, ...]:
    """모델이 done이라 한 '설치 파일' 요구를 코드가 확인한다: 설치 파일이 작업 폴더에 없으면 not_done으로 바꾼다."""
    if not requirements or not any("설치 파일" in r.text and r.status == "done" for r in requirements):
        return requirements
    if has_installer(root):
        return requirements
    return tuple(
        replace(r, status="not_done", evidence="코드 확인: 작업 폴더에 설치 파일(.dmg, .pkg, .exe, .msi)이 없음")
        if "설치 파일" in r.text and r.status == "done" else r
        for r in requirements)


# ---------------------------------------------------------------- 계획 도구 정리(2F-24)
PLAN_MIN_TOOL_USES = 3  # 단순 실행 요청에서 이번 턴 도구 호출이 이보다 적으면 plan_set을 막는다
SHORT_FOLLOWUP_MAX_CHARS = 20
_SHORT_FOLLOWUP_RE = re.compile(
    r"(다\s*(한|했|된|됐)\s*(거야|건가|거니|니|나요|어요|어)?\s*\??$"
    r"|끝났|완료\s*(됐|했)|^(다시\s*)?(실행|시작|계속)(해|시켜)?\s*(줘|주세요|줄래)?[.!]?$"
    r"|어떻게\s*(됐|돼)|진행\s*(상황|됐)|상태\s*(어때|는|알려))"
)
_SIMPLE_RUN_RE = re.compile(
    r"(실행|시작|켜|띄워|돌려|구동|조회|확인|보여|알려|상태|열어)(\s*(해|시켜))?\s*(줘|주세요|줄래)?|\b(run|start|launch|show|status)\b",
    re.I)
_MULTI_STEP_RE = re.compile(r"(만들|구현|작성|수정|고치|추가|삭제|정리|설치|배포|빌드|리팩터|그리고|\s및\s|,|，)")
SIMPLE_RUN_MAX_CHARS = 60


def is_short_followup(message: str) -> bool:
    """'다 한 거야?', '실행해줘' 같은 짧은 후속 요청인가."""
    text = " ".join((message or "").split())
    return 0 < len(text) <= SHORT_FOLLOWUP_MAX_CHARS and _SHORT_FOLLOWUP_RE.search(text) is not None


def is_simple_run_request(message: str) -> bool:
    """'이 컴퓨터의 나노봇 스킬을 실행해줘'처럼 실행·조회 하나짜리 단순 요청인가(여러 단계 작업 표현이 없을 때)."""
    text = " ".join((message or "").split())
    if not text or len(text) > SIMPLE_RUN_MAX_CHARS or _MULTI_STEP_RE.search(text):
        return False
    return _SIMPLE_RUN_RE.search(text) is not None or is_short_followup(text)
