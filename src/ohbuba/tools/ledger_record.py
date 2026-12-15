"""ledger_record: 검사로 만들 수 없는 지시와 결정을 장부에 적는다."""

from __future__ import annotations

from typing import Any

from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description


class LedgerRecord:
    name = "ledger_record"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["instruction", "decision"]},
            "text": {"type": "string"},
            "quote": {"type": "string"},
        },
        "required": ["kind", "text"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        actions = env.actions
        if actions is None:
            raise ToolError("장부에 쓸 수 없음", "이 환경에는 장부가 없습니다.", "장부 없이 진행하세요.")
        text = args["text"].strip()
        if not text:
            raise ToolError("text가 비어 있음", "기록할 내용이 없습니다.", "지시나 결정을 한 문장으로 적어 다시 호출하세요.")
        quote = args.get("quote")
        if args["kind"] == "instruction" and not (quote and quote.strip()):
            raise ToolError(
                "지시에는 사용자 메시지의 원문 인용이 필요함",
                "quote 없이 지시를 장부에 적을 수 없습니다.",
                "사용자가 실제로 쓴 구절을 quote에 그대로 넣어 다시 호출하세요.",
            )
        return ToolResult(True, actions.ledger_record(args["kind"], text, quote))
