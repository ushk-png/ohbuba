"""작업카드 전용 도구 세 개(작업카드 단계 1, Rev 2.57).

- workbench_find: 연관 카드 조회(읽기만).
- workbench_create: 새 카드를 곧바로 만든다(확인 카드 없음, 되돌리기·실행당 3장·총 500장).
- workbench_update: 기존 카드에 한 일·할 일·막힌 것·다음 한 걸음·완료로 보임을 더한다(호출 한 번이 되돌리기 묶음 하나,
  실행당 5번). 카드 완료·삭제·제목·내 메모·사용자가 고친 칸·사용자가 체크한 항목은 바꾸지 못한다.

두 쓰기 도구는 `workbench_write`를 선언하고, 관문이 판정 모듈의 '작업카드 내부 쓰기' 규칙으로 통과 + 기록한다
(밖으로 나가는 행동이 아니라 승인 카드를 띄우지 않는다). 보호 폴더(~/.ohbuba/workbench/)에 대한 파일·셸 도구의
직접 접근 제한은 그대로다.
"""

from __future__ import annotations

import json
from typing import Any

from ohbuba import workbench
from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description

_LINES = {"type": "string"}  # 줄마다 한 항목(배열보다 정의가 짧다)


def _index(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError("작업카드 인자 오류", "next는 할 일 번호(0부터)여야 합니다.", "번호를 고쳐 다시 호출하세요.")
    return value


def _over_limit(env: ToolEnv, name: str, cap: int, what: str) -> None:
    if env.counters.get(name, 0) >= cap:
        raise ToolError(f"작업카드 {what} 한도", f"한 실행에서 카드 {what}는 {cap}번까지입니다.",
                        "이번 실행에서는 더 하지 말고, 사용자에게 한도에 닿았다고 알리세요.")


class WorkbenchFind:
    name = "workbench_find"
    action_class = ActionClass.READ
    approval_scope = Scope.READ
    external_source = True  # 카드 제목·할 일에 외부 글이 들어 있을 수 있다
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10},
        },
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        try:
            result = workbench.find_candidates(str(args.get("query") or ""), limit=int(args.get("limit", 5)))
        except workbench.WorkbenchError as exc:
            raise ToolError("작업카드 조회 실패", str(exc), "검색어를 고쳐 다시 호출하세요.") from exc
        if result["ambiguous"]:
            result["guidance"] = "비슷한 카드가 여럿입니다. 묻지 말고 가장 최근에 연결·갱신된 카드에 넣고, 다른 카드로 옮길 수 있다고 알리세요."
        return ToolResult(ok=True, text=json.dumps(result, ensure_ascii=False))


class WorkbenchCreate:
    name = "workbench_create"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    workbench_write = True  # 판정 모듈의 '작업카드 내부 쓰기' 규칙(통과 + 기록)
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {"title": {"type": "string"}, "goal": {"type": "string"}, "log": _LINES, "todo": _LINES,
                       "blocked": _LINES, "next": {"type": "integer"}},
        "required": ["title"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        _over_limit(env, self.name, workbench.MAX_CREATES_PER_RUN, "만들기")
        try:
            result = workbench.ai_create(
                title=str(args.get("title", "")), goal=str(args.get("goal") or ""), done=args.get("log"),
                todo=args.get("todo"), blocked=args.get("blocked"), next_index=_index(args.get("next")),
                external=bool(env.workbench_external), conversation_id=env.conversation_id,
                request=env.user_request,
            )
        except workbench.WorkbenchError as exc:
            raise ToolError("작업카드 만들기 실패", str(exc), "인자를 확인하거나 사용자에게 이유를 알리세요.") from exc
        env.counters[self.name] = env.counters.get(self.name, 0) + 1
        return ToolResult(ok=True, text=json.dumps(result, ensure_ascii=False))


class WorkbenchUpdate:
    name = "workbench_update"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    workbench_write = True  # 판정 모듈의 '작업카드 내부 쓰기' 규칙(통과 + 기록)
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {"id": {"type": "string"}, "log": _LINES, "todo": _LINES, "blocked": _LINES,
                       "next": {"type": "integer"}, "suggest": {"type": "array", "items": {"type": "integer"}},
                       "reason": {"type": "string"}, "auto": {"type": "boolean"}},
        "required": ["id"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        _over_limit(env, self.name, workbench.MAX_UPDATES_PER_RUN, "갱신")
        try:
            result = workbench.ai_update(
                task_id=str(args.get("id", "")), done=args.get("log"), todo=args.get("todo"),
                blocked=args.get("blocked"), next_index=_index(args.get("next")), suggest=args.get("suggest"),
                reason=str(args.get("reason") or ""), external=bool(env.workbench_external),
                auto=args.get("auto") is True,
            )
        except workbench.WorkbenchError as exc:
            raise ToolError("작업카드 갱신 실패", str(exc), "인자를 확인하거나 사용자에게 이유를 알리세요.") from exc
        env.counters[self.name] = env.counters.get(self.name, 0) + 1
        return ToolResult(ok=True, text=json.dumps(result, ensure_ascii=False))


__all__ = ["WorkbenchCreate", "WorkbenchFind", "WorkbenchUpdate"]
