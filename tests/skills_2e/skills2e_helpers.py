"""2-E 스킬 시험(S1~S6, S12~S14, S16~S18) 공용 도우미.

블랙박스 원칙: 가짜 모델이 도구 호출을 내고, 카드·알림·파일·기록·명령 출력으로 확인한다. 실제 모델은 부르지 않는다.
2-C 시험 도우미(Rig2C 등)를 그대로 쓴다.
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for extra in (HERE.parent, HERE.parent / "approval_2c"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from common import (  # noqa: E402
    Rig2C,
    ScriptedApprover,
    call,
    log_rows,
    ohbuba_home,
    text_response,
    write_config,
)

from ohbuba.config import Config  # noqa: E402
from ohbuba.skills.store import SkillSettings, SkillStore  # noqa: E402
from ohbuba.tools.registry import default_registry  # noqa: E402

BODY = "1. 제목을 먼저 쓴다.\n2. 요점을 세 줄로 정리한다.\n"


def skill_md(name: str, desc: str = "회의 메모를 보고서로 정리하는 방법", body: str = BODY,
             not_for: str = "코드 수정", summary: str = "회의 메모를 보고서로 정리") -> str:
    return f"---\nname: {name}\ndescription: {desc}\nsummary: {summary}\nnot_for: {not_for}\n---\n{body}"


def store_now(config: Config | None = None) -> SkillStore:
    """앱 밖에서(사용자가 미리 해 둔 것처럼) 스킬 저장소를 연다. 커널과 같은 임시 홈을 쓴다."""
    cfg = config or Config()
    return SkillStore(ohbuba_home(), SkillSettings.from_raw(cfg.raw), builtin=frozenset(default_registry().names))


def install(name: str, **kw) -> dict:
    """승인까지 마친 스킬 하나(사용자가 전에 승인해 둔 상태)."""
    store = store_now()
    draft = store.write_draft({"SKILL.md": skill_md(name, **kw)}, mode="new", requested=True)
    return store.approve(draft.id)


def draft_call(content: str, mode: str = "new", refs: dict | None = None, note: str | None = None):
    args = {"mode": mode, "content": content}
    if refs is not None:
        args["references"] = refs
    return call("skill_draft_write", args, note)


def load_call(name: str):
    return call("skill_load", {"name": name})


def tool_texts(r: Rig2C) -> list[str]:
    return [str(m["content"]) for m in r.rig.session.conversation if m["role"] == "tool"]


def review_cards(r: Rig2C) -> list:
    return [c for c in r.cards if c.tool == "skill_review"]


def scripted_review(approver: ScriptedApprover, replies: list[tuple[str, str]]) -> None:
    """검토 카드 대답 대역. replies: ("approve"|"changes"|"reject"|"pending", 이유). 다른 카드는 원래 대답을 쓴다."""
    replies = list(replies)
    original = approver.ask

    def ask(card):
        if card.tool != "skill_review":
            return original(card)
        approver.cards.append(card)
        kind, reason = replies.pop(0) if len(replies) > 1 else replies[0]
        approver.last_outcome = "expired" if kind == "pending" else "answered"
        approver.last_choice = "alt" if kind == "reject" else ("yes" if kind == "approve" else "no")
        approver.last_reason = reason
        approver.last_channel = "cli"
        return kind == "approve"

    approver.ask = ask


__all__ = ["Rig2C", "ScriptedApprover", "call", "log_rows", "ohbuba_home", "text_response", "write_config", "BODY",
           "skill_md", "store_now", "install", "draft_call", "load_call", "tool_texts", "review_cards", "scripted_review"]
