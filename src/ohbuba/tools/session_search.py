"""session_search: 지난 대화(사용자 발화와 최종 답변)를 낱말로 찾는다. 읽기만 하고 모델 호출 비용이 없다."""

from __future__ import annotations

from typing import Any

from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.sessionlog import render, search_terms
from ohbuba.tools.base import ToolEnv, ToolResult, load_description

MAX_CALLS_PER_REQUEST = 3
MAX_TOKENS = 1500


class SessionSearch:
    name = "session_search"
    action_class = ActionClass.READ
    approval_scope = Scope.READ
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "project": {"type": "string"},
            "days": {"type": "integer"},
        },
        "required": ["query"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        log = env.session_log
        if log is None:
            return ToolResult(True, "상태: search_failed\n세션 기록 색인을 쓸 수 없습니다. '검색을 못 했다'고 알리세요.")
        used = env.counters.get("session_search", 0)
        limit = int(env.limits.search_max_calls)
        if used >= limit:
            raise ToolError(
                "이번 요청의 session_search 호출 한도에 닿음",
                f"한 요청당 {limit}회까지 부를 수 있습니다.",
                "지금까지 찾은 결과로 답하거나, 못 찾았다고 사용자에게 알리세요.",
            )
        env.counters["session_search"] = used + 1
        query = str(args["query"])
        result = log.search(query, session_id=env.session_id, project=str(args.get("project") or ""),
                            days=args.get("days"))
        return ToolResult(True, render(result, max_tokens=int(env.limits.search_max_tokens), terms=search_terms(query)),
                          keep_full=True)
