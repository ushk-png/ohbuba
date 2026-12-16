"""로컬 검토 카드(스킬). 승인은 이 컴퓨터(CLI, 127.0.0.1 웹)에서만 되고 자동 모드도 대신 승인하지 못한다."""

from __future__ import annotations

import re
from typing import Any

from ohbuba.safety.approval import Card, action_hash
from ohbuba.skills import hints as hints_mod
from ohbuba.skills.meta import NO_NOT_FOR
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
