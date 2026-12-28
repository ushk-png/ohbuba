"""knowhow_draft_write: 한 줄 초안 → 이 컴퓨터의 승인 카드(고쳐서 승인 가능) → 저장. 저장·수정·삭제를 직접 하는 도구는 없다."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ohbuba.errors import ToolError
from ohbuba.knowhow.store import KnowhowStore, reject_reason
from ohbuba.memory import rules
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.approval import Card, action_hash
from ohbuba.safety.scope import Scope
from ohbuba.safety.secrets import redact
from ohbuba.tools.base import ToolEnv, ToolResult, load_description

ASKED = "노하우"


@dataclass
class KnowhowContext:
    store: KnowhowStore
    review: Callable[[Card], tuple[bool, str | None]] | None  # (승인, 사용자가 카드에서 고친 글). 예약 실행은 None
    remote: Callable[[], bool]
    off: Callable[[], str]  # 저장을 막는 이유(기억 끔, "저장하지 마"). 없으면 빈 글
    source: Callable[[], str] = lambda: ""  # 사용자가 건넨 자료의 출처(웹 주소, 문서 이름). 코드가 채운다
    saved: Callable[[str, str], None] = lambda item_id, source: None
    when: Callable[[], str] = lambda: "대화를 시작할 때 붙습니다."  # 도구에 딸리지 않은 노하우가 붙는 때


def build_card(text: str, args: dict[str, str], when: str, source: str = "") -> Card:
    risky = bool(rules.RISKY_WORDS.search(text))
    warning = "sudo·curl·rm -rf 같은 낱말이 있습니다. 내용을 확인한 뒤 승인하세요." if risky else None
    where = "이 프로젝트" if args["scope"] == "project" else "모든 프로젝트"
    return Card(
        title="노하우 저장",
        tool="knowhow_save",
        command_text=text,
        impact=f"{where}에서 참고로 붙습니다. {when}" + (f" 출처: {source}" if source else ""),
        reversible="예. 기억 화면의 노하우 목록에서 삭제합니다.",
        reasons=[when, *([warning] if warning else [])],
        warning=warning,
        action_hash=action_hash("knowhow_save", args),
        args=args,
        risk="local",
        scope="config",
        protected=True,
        decided=True,
        alt="거절",
        risk_text="설정 변경(노하우 저장)",
        tier="protected",
        knowhow={"text": text, "when": when, "where": where, **({"source": source} if source else {})},
    )


class KnowhowDraftWrite:
    name = "knowhow_draft_write"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "tool": {"type": "string"},
            "program": {"type": "string"},
            "scope": {"type": "string", "enum": ["project", "user"]},
        },
        "required": ["text"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def tier_hint(self, args: dict[str, Any], env: ToolEnv) -> str:
        return "read"  # 저장은 이 도구 안의 로컬 승인 카드만 한다(카드가 두 번 뜨지 않게)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        ctx = env.knowhow
        if ctx is None or ctx.review is None:
            raise ToolError("여기서는 노하우를 저장할 수 없음", "예약 실행처럼 사용자가 없는 실행에서는 저장하지 않습니다.", "")
        if ctx.remote():
            raise ToolError("원격에서는 노하우를 저장할 수 없음", "노하우 승인은 이 컴퓨터에서만 합니다.",
                            "사용자에게 이 컴퓨터에서 요청하라고 안내하세요.")
        if ctx.off():
            raise ToolError("노하우를 저장하지 않음", ctx.off(), "다시 저장하려 하지 마세요.")
        if not env.user_texts or ASKED not in env.user_texts[-1]:
            raise ToolError("노하우 저장 요청이 없음", "이번 사용자 메시지에 노하우로 저장해 달라는 말이 없습니다.",
                            "스스로 저장하지 마세요.")
        text = str(args["text"]).strip()
        reason = reject_reason(text)
        if reason:
            raise ToolError("노하우로 저장하지 않음", reason, "내용을 고쳐 다시 시도하거나 저장하지 마세요.")
        scope = str(args.get("scope") or "project")
        bound, when = {}, ctx.when()
        tool = str(args.get("tool") or "").strip()
        if tool:
            wanted = str(args.get("program") or "").strip()
            hit = next((f for f in reversed(env.failures)
                        if f["tool"] == tool and (not wanted or f["program"] == wanted)), None)
            if hit is None:
                when = f"직전 실패 기록이 없어, 도구 실패 때가 아니라 {ctx.when()}"
            else:
                bound = {"tool": tool, "program": hit["program"], "code": hit["code"], "shape": hit["shape"]}
                label = " · ".join(x for x in (tool, hit["program"], f"종료 코드 {hit['code']}" if hit["code"] != "-" else "")
                                   if x)
                when = redact(f"{label} 실패가 같은 모양일 때만 결과 뒤에 붙습니다(오류: {hit['line']}).")
        source = ctx.source()
        card = build_card(text, {"text": text, "scope": scope, **bound, **({"source": source} if source else {})},
                          when, source)
        approved, edited = ctx.review(card)
        if not approved:
            return ToolResult(True, "사용자가 승인하지 않아 저장하지 않았습니다. 다시 만들지 마세요.")
        final = (edited or "").strip() or text
        reason = reject_reason(final)
        if reason:
            raise ToolError("고친 글을 저장하지 않음", reason, "저장하지 않았다고 사용자에게 알리세요.")
        item = ctx.store.add(final, scope=scope, **bound)
        ctx.saved(item.id, source)
        return ToolResult(True, f"노하우를 저장했습니다: {final}\n{when} (기억 화면의 노하우에서 삭제)")
