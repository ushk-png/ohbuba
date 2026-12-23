"""작업대 2단계 전용 도구 세 개(Rev 2.49).

- workbench_find: 연관 후보 조회(읽기만).
- workbench_propose: 새 작업대 초안 또는 기존 작업대 반영 제안을 drafts에만 기록(사용자가 초안 카드에서 확인해야 저장).
- workbench_note: 기존 작업대에 AI 진행 메모와 '완료로 보임' 표시만 기록(완료 처리·제목/내용 수정·삭제 불가).

보호 폴더(~/.ohbuba/workbench/)에 대한 파일·셸 도구의 직접 접근 제한은 그대로 유지된다.
"""

from __future__ import annotations

import json
from typing import Any

from ohbuba import workbench
from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description


class WorkbenchFind:
    name = "workbench_find"
    action_class = ActionClass.READ
    approval_scope = Scope.READ
    external_source = True  # 작업대 제목·현황에 외부 글이 들어 있을 수 있다
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        "required": ["query"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        try:
            result = workbench.find_candidates(str(args["query"]), limit=int(args.get("limit", 5)))
        except workbench.WorkbenchError as exc:
            raise ToolError("작업대 조회 실패", str(exc), "검색어를 고쳐 다시 호출하세요.") from exc
        if result["ambiguous"]:
            result["guidance"] = "비슷한 후보가 여럿입니다. 임의로 고르지 말고 사용자에게 물어보세요."
        return ToolResult(ok=True, text=json.dumps(result, ensure_ascii=False))


class WorkbenchPropose:
    name = "workbench_propose"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["create", "update"]},
            "target_id": {"type": "string"},
            "title": {"type": "string"},
            "topic": {"type": "string"},
            "summary": {"type": "string"},
            "waiting_for": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": ["kind"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def tier_hint(self, args: dict[str, Any], env: ToolEnv) -> str:
        return "read"  # 초안만 기록하고 실제 tasks는 사용자가 초안 카드에서 [확인]해야만 바뀐다(이중 카드 방지)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        try:
            draft = workbench.propose_draft(
                kind=str(args["kind"]),
                target_id=str(args["target_id"]) if args.get("target_id") else None,
                title=str(args.get("title", "")),
                topic=str(args.get("topic", "")),
                summary=str(args.get("summary", "")),
                waiting_for=str(args.get("waiting_for", "")),
                reason=str(args.get("reason", "")),
                external_text=bool(env.workbench_external),
            )
        except workbench.WorkbenchError as exc:
            raise ToolError("작업대 초안 작성 실패", str(exc), "인자를 확인한 뒤 다시 제안하세요.") from exc
        payload = {
            "draft_id": draft["id"],
            "kind": draft["kind"],
            "target_id": draft["target_id"],
            "external_text": draft["external_text"],
            "blocked_fields": draft["blocked_fields"],
            "saved_to_tasks": False,
            "guidance": "초안 카드를 만들었습니다. 사용자가 작업대 패널에서 [확인]해야 저장됩니다.",
        }
        return ToolResult(ok=True, text=json.dumps(payload, ensure_ascii=False))


class WorkbenchNote:
    name = "workbench_note"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "target_id": {"type": "string"},
            "text": {"type": "string"},
            "completion_suggested": {"type": "boolean"},
            "completion_reason": {"type": "string"},
        },
        "required": ["target_id", "text"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def tier_hint(self, args: dict[str, Any], env: ToolEnv) -> str:
        return "read"  # 기존 작업대에 AI 메모와 '완료로 보임' 표시만 붙인다(상태·제목·내용 불변)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        try:
            result = workbench.add_ai_note(
                target_id=str(args["target_id"]),
                text=str(args["text"]),
                external_text=bool(env.workbench_external),
                completion_suggested=bool(args.get("completion_suggested", False)),
                completion_reason=str(args.get("completion_reason", "")),
            )
        except workbench.WorkbenchError as exc:
            raise ToolError("작업대 메모 추가 실패", str(exc), "작업 id와 메모 내용을 확인하세요.") from exc
        return ToolResult(ok=True, text=json.dumps(result, ensure_ascii=False))


__all__ = ["WorkbenchFind", "WorkbenchNote", "WorkbenchPropose"]
