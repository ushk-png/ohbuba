"""intent_set: 모델이 이해 기록(관계, 유형, 완료 조건, 추측)을 적는 도구. 컴퓨터를 건드리지 않는다.

커널은 이 도구를 승인 게이트를 거치지 않고 바로 실행하며, 도구 호출 횟수·단계 상한·영수증에 세지 않는다.
"""

from __future__ import annotations

from typing import Any

from ohbuba.errors import ToolError
from ohbuba.kernel.intent import DONE_SOURCES, RELATIONS, TYPES
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description


class IntentSet:
    name = "intent_set"
    action_class = ActionClass.READ
    approval_scope = Scope.READ
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "relation": {"type": "string", "enum": list(RELATIONS)},
            "items": {"type": "array", "items": {"type": "object", "properties": {
                "goal": {"type": "string"},
                "type": {"type": "string", "enum": list(TYPES[1:])},
                "research_first": {"type": "boolean"},
                "done_when": {"type": "string"},
                "done_source": {"type": "string", "enum": list(DONE_SOURCES)},
                "fix_item": {"type": "integer"},
            }, "required": ["goal", "type"]}},
            "guesses": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["relation", "items"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        record = getattr(env.actions, "intent_record", None)
        if not callable(record):
            raise ToolError("기록할 곳이 없음", "이 환경에는 이해 기록이 없습니다.", "기록 없이 진행하세요.")
        return ToolResult(True, record(args))
