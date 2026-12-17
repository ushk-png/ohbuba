"""로컬 검토 카드(스킬). 승인은 이 컴퓨터(CLI, 127.0.0.1 웹)에서만 되고 자동 모드도 대신 승인하지 못한다."""

from __future__ import annotations

import re
from typing import Any

from ohbuba.safety.approval import Card, action_hash
from ohbuba.skills import hints as hints_mod
from ohbuba.skills.meta import AUTO_SUMMARY, NO_NOT_FOR
from ohbuba.skills.store import Draft

LOCAL_RISK = "local"
CREATE_WORDS = re.compile(r"(스킬|skill).{0,30}(만들|저장|추가|수정|고쳐|바꿔|편집|가져|등록|생성|create|save|make|edit)"
                          r"|(만들|저장|추가|수정|고쳐|바꿔|편집|등록|생성).{0,30}(스킬|skill)", re.I | re.S)
YES_WORDS = re.compile(r"^\s*(네|넵|예|응|어|좋아|그래|저장해|저장해 줘|저장해줘|ㅇㅇ|ok|okay|yes|y)\W*$", re.I)
PROPOSAL = "스킬로 저장할까요?"
NOT_REQUESTED = ("이번 사용자 메시지에 스킬 만들기 요청이 보이지 않습니다. 모델이 스스로 시작한 것일 수 있으니 "
                 "직접 요청한 것이 아니면 거절하세요.")


def was_requested(message: str, previous_answer: str = "") -> bool:
    """이번 사용자 메시지에 만들기 요청이 있었나(글자 비교). `/스킬 만들기`, 말로 요청, 저장 제안에 '네'."""
    text = message or ""
    if text.strip().startswith(("/스킬 만들기", "/스킬 가져오기")) or CREATE_WORDS.search(text):
        return True
    return bool(YES_WORDS.match(text)) and PROPOSAL in (previous_answer or "")


def _summary_change(previous: Any, summary: str) -> str:
    """수정 카드: 이전 승인 버전과 summary가 다르면 '이전 → 새'(이전에 없었으면 자동 요약이라고 적는다)."""
    if previous is None:
        return ""
    before = getattr(previous, "summary", "") or AUTO_SUMMARY
    return "" if before == summary else f"{before} → {summary}"


def build_card(draft: Draft, checked: dict[str, Any], *, requested: bool) -> Card:
    meta = checked["meta"]
    hints = checked["hints"]
    band = hints_mod.summary(hints)
    mode = checked["mode"]
    similar = checked.get("similar") or []
    review = {
        "draft_id": draft.id,
        "kind": "스킬",
        "name": meta.name,
        "description": meta.description,
        "summary": meta.summary or AUTO_SUMMARY,  # F0-a: summary 없는 예전 스킬의 다시 검토는 자동 요약 줄로 보인다
        "summary_change": _summary_change(checked.get("previous"), meta.summary or AUTO_SUMMARY),
        "not_for": meta.not_for or NO_NOT_FOR,
        "mode": mode,
        "mode_label": "수정(새 버전)" if mode == "edit" else "새로 만들기",
        "similar": similar,
        "similar_text": (", ".join(f"{s['name']}({int(s['score'] * 100)}%)" for s in similar) or "없음")
        + " · 단어 겹침으로 찾았으며 완전하지 않습니다",
        "requested": requested,
        "request_text": "있음" if requested else "없음 ⚠ " + NOT_REQUESTED,
        "band": band,
        "hints": [h.as_dict() for h in hints],
        "hint_lines": hints_mod.lines(hints),
        "files": checked["files"],
        "diff": checked.get("diff", ""),
        "hash": checked["hash"],
        "source": draft.meta.get("source", ""),
        "source_hash": draft.meta.get("source_hash", ""),
        "buttons": ["승인", "수정 요청", "거절"],
    }
    reasons = [f"위험 힌트: {band}"]
    if not requested:
        reasons.insert(0, NOT_REQUESTED)
    args = {"draft": draft.id, "hash": checked["hash"]}
    return Card(
        title=f"스킬 검토: {meta.name} ({review['mode_label']})",
        tool="skill_review",
        command_text=f"{meta.name}: {meta.description}",
        impact="승인하면 다음 새 대화부터 스킬 목록에 보이고 모델이 skill_load로 지침을 불러올 수 있습니다.",
        reversible="예. /스킬 끄기, /스킬 되돌리기, /스킬 삭제(7일 휴지통)로 되돌릴 수 있습니다.",
        reasons=reasons,
        warning=None if requested else NOT_REQUESTED,
        action_hash=action_hash("skill_review", args),
        args=args,
        risk=LOCAL_RISK,
        scope="config",
        protected=True,
        decided=True,
        alt="거절",
        risk_text="설정 변경(스킬 활성화) · 이 컴퓨터에서만 승인",
        tier="protected",
        skill_review=review,
    )


def outcome_of(approver: Any, approved: bool) -> tuple[str, str]:
    """(결과, 수정 요청 이유). 결과: approved / changes / rejected / pending."""
    if approved:
        return "approved", ""
    last = getattr(approver, "last_outcome", None)
    if last == "expired" or (last is None and not hasattr(approver, "last_reason")):
        return "pending", ""  # 답을 받지 못했다: 초안은 남고 설정 화면의 [검토]에서 이어 간다
    choice = getattr(approver, "last_choice", "")
    reason = " ".join(str(getattr(approver, "last_reason", "") or "").split())[:300]
    if choice != "alt" and reason:
        return "changes", reason
    return "rejected", ""


# ---------------------------------------------------------------- 사용자 도구(2-E 도구)
TOOL_CREATE_WORDS = re.compile(r"(도구|tool).{0,30}(만들|저장|추가|수정|고쳐|바꿔|편집|가져|등록|생성|create|save|make|edit)"
                               r"|(만들|저장|추가|수정|고쳐|바꿔|편집|등록|생성).{0,30}(도구|tool)", re.I | re.S)
TOOL_NOT_REQUESTED = ("⚠ 이번 사용자 메시지에 도구 만들기 요청이 보이지 않습니다. 모델이 스스로 시작한 것일 수 있습니다. "
                      "도구는 내 컴퓨터에서 코드를 실행하므로, 직접 요청한 것이 아니면 반드시 거절하세요.")


def was_tool_requested(message: str) -> bool:
    """이번 사용자 메시지에 도구 만들기 요청이 있었나(글자 비교). 도구는 저장 제안에 '네'로 시작하지 않는다."""
    text = message or ""
    return text.strip().startswith(("/도구 만들기", "/도구 가져오기")) or bool(TOOL_CREATE_WORDS.search(text))


def code_check_text(hints: list[Any]) -> str:
    warn = sum(1 for h in hints if h.level == hints_mod.WARN)
    caution = sum(1 for h in hints if h.level == hints_mod.CAUTION)
    parts = [f"경고 {warn}개"] if warn else []
    if caution:
        parts.append(f"주의 {caution}개")
    return "코드를 확인했습니다" + (f" ({', '.join(parts)}를 확인했습니다)" if parts else "")


def schedule_remote_text(meta: Any, settings: Any = None) -> str:
    """검토 카드·`/도구 보기`의 '예약·원격' 줄. 사용자 결정(2-E)으로 기본은 선언과 상관없이 둘 다 쓴다."""
    any_schedule = getattr(settings, "tools_schedule_any", True)
    any_remote = getattr(settings, "tools_remote_any", True)
    sched = ("가능(예약에 이 도구를 지정하면, 예약의 승인 범위 안에서)" if any_schedule or meta.schedule_ok else "불가")
    if any_remote:
        remote = "가능(모든 위험 단계, 고위험 카드도 Telegram에서 승인)"
    else:
        remote = "가능(중위험 이하일 때)" if meta.remote_ok else "불가"
    return f"예약 실행 {sched} · Telegram {remote}"


def build_tool_card(draft: Draft, checked: dict[str, Any], *, requested: bool, settings: Any = None) -> Card:
    from ohbuba.skills import toolrisk
    from ohbuba.skills.toolmeta import ACCESS_LABELS, RISK_LABELS
    from ohbuba.skills.toolstore import (
        NEW_CONVERSATION,
        NO_SANDBOX,
        READ_CHECK_TEXT,
        REMAINING_RISKS,
    )

    meta = checked["meta"]
    hints = checked["hints"]
    band = hints_mod.summary(hints)
    mode = checked["mode"]
    similar = checked.get("similar") or []
    unconfirmed = toolrisk.definition_tier(meta, read_confirmed=False)
    confirmed = toolrisk.definition_tier(meta, read_confirmed=True)
    effective = RISK_LABELS[unconfirmed] + (f" (읽기 확인 상자를 체크하면 {RISK_LABELS[confirmed]})" if confirmed != unconfirmed else "")
    env_warn = meta.env_warnings()
    paths = [f"{p.name}: {ACCESS_LABELS[p.access]}" for p in meta.path_params]
    others = [f"{p.name}({p.type}{'' if p.required else ', 선택'})" for p in meta.params if not p.path]
    review = {
        "draft_id": draft.id,
        "kind": "도구",
        "name": meta.name,
        "model_name": meta.model_name,
        "description": meta.description,
        "not_for": meta.not_for,
        "mode": mode,
        "mode_label": "수정(새 버전)" if mode == "edit" else "새로 만들기",
        "effective_risk": effective,
        "declared_risk": RISK_LABELS[meta.risk],
        "inputs": ", ".join(others) or "없음",
        "path_params": ", ".join(paths) or "없음",
        "command": " ".join(meta.command),
        "env": ", ".join(meta.env) + (f" ⚠ 토큰·키 이름: {', '.join(env_warn)}" if env_warn else ""),
        "network": {"yes": "쓴다고 선언(막지 못함)", "no": "안 쓴다고 선언(확인하지 못함)"}.get(meta.network, "알 수 없음"),
        "schedule_remote": schedule_remote_text(meta, settings),
        "timeout": f"{meta.timeout_sec}초",
        "similar": similar,
        "similar_text": (", ".join(f"{s['name']}({int(s['score'] * 100)}%)" for s in similar) or "없음")
        + " · 단어 겹침으로 찾았으며 완전하지 않습니다",
        "requested": requested,
        "request_text": "있음" if requested else "없음 " + TOOL_NOT_REQUESTED,
        "band": band,
        "hints": [h.as_dict() for h in hints],
        "hint_lines": hints_mod.lines(hints),
        "files": checked["files"],
        "diff": checked.get("diff", ""),
        "hash": checked["hash"],
        "source": draft.meta.get("source", ""),
        "source_hash": draft.meta.get("source_hash", ""),
        "checks_required": ["code"],
        "checks_optional": ["read"] if meta.risk == "read" else [],
        "code_check_text": code_check_text(hints),
        "read_check_text": READ_CHECK_TEXT if meta.risk == "read" else "",
        "no_sandbox": NO_SANDBOX,
        "remaining_risks": list(REMAINING_RISKS),
        "new_conversation": NEW_CONVERSATION,
        "buttons": ["승인", "수정 요청", "거절"],
    }
    reasons = [f"위험 힌트: {band}", NO_SANDBOX]
    if not requested:
        reasons.insert(0, TOOL_NOT_REQUESTED)
    args = {"draft": draft.id, "hash": checked["hash"]}
    return Card(
        title=f"도구 검토: {meta.name} ({review['mode_label']}) · 실효 위험 {RISK_LABELS[unconfirmed]}",
        tool="tool_review",
        command_text=f"{meta.model_name}: {meta.description}",
        impact="승인하면 새 대화부터 모델이 이 도구를 부를 수 있습니다. 도구는 내 컴퓨터에서 사용자 계정 권한으로 코드를 실행합니다.",
        reversible="도구 등록은 /도구 끄기, /도구 되돌리기, /도구 삭제(7일 휴지통)로 되돌릴 수 있습니다. 도구가 한 일은 되돌리지 못할 수 있습니다.",
        reasons=reasons,
        warning=None if requested else TOOL_NOT_REQUESTED,
        action_hash=action_hash("tool_review", args),
        args=args,
        risk=LOCAL_RISK,
        scope="config",
        protected=True,
        decided=True,
        alt="거절",
        risk_text="설정 변경(도구 활성화) · 이 컴퓨터에서만 승인",
        tier="protected",
        skill_review=review,
    )
