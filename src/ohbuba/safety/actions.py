"""행동 분류. 밖으로 나가는 변경은 도구 종류로 판단한다(명령 문자열을 해석해 추정하지 않는다)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from ohbuba.errors import ToolError


class ActionClass(StrEnum):
    READ = "read"  # 읽기
    WORKSPACE_WRITE = "workspace_write"  # 작업 공간 안 쓰기
    OUTBOUND = "outbound"  # 밖으로 나가는 변경(푸시, 발송, 외부 쓰기)


@dataclass(frozen=True)
class ActionPreview:
    """승인 카드에 그대로 보일 내용. 밖으로 나가는 도구와 개별 승인 도구가 만든다."""

    command_text: str  # 실행할 명령 전문
    impact: str  # 예상 영향
    reversible: str  # 되돌릴 수 있는지
    reason: str  # 이 행동이 왜 필요한가(모델이 준 이유가 아니라 도구가 아는 사실)
    dry_run: str | None = None  # 미리 돌려 보기 결과
    warning: str | None = None  # 카드 맨 위에 크게 보일 경고(예: 되돌릴 수 없음)
    alt: str | None = None  # 승인·거절 말고 하나 더 고를 수 있는 동작의 버튼 이름(예: "지금 바로 한 번 실행")


def needs_individual_approval(tool: Any) -> bool:
    """밖으로 나가는 도구와 삭제처럼 개별 승인이 선언된 도구."""
    return tool.action_class is ActionClass.OUTBOUND or getattr(tool, "approval", "none") == "each"


def validate_declaration(tool: Any) -> None:
    """새 도구는 분류를 선언해야 등록된다. 선언이 없거나 틀리면 등록 불가."""
    cls = getattr(tool, "action_class", None)
    name = getattr(tool, "name", "?")
    if not isinstance(cls, ActionClass):
        raise ToolError(
            f"도구 `{name}`을 등록할 수 없음",
            "행동 분류(action_class)가 선언되지 않았거나 ActionClass가 아닙니다.",
            "도구에 action_class = ActionClass.READ / WORKSPACE_WRITE / OUTBOUND 중 하나를 선언하세요.",
        )
    if getattr(tool, "approval", "none") not in ("none", "each"):
        raise ToolError(f"도구 `{name}`의 approval 값이 틀림", "none 또는 each여야 합니다.", "고쳐 다시 등록하세요.")
    if needs_individual_approval(tool) and not callable(getattr(tool, "preview", None)):
        raise ToolError(
            f"도구 `{name}`을 등록할 수 없음",
            "밖으로 나가거나 개별 승인이 필요한 도구는 승인 카드용 preview(args, env)가 있어야 합니다.",
            "preview를 구현하세요.",
        )
