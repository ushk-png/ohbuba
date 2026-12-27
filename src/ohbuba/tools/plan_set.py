"""plan_set: 모델이 계획을 만드는 도구. 바로 답하는 경로에서는 부를 수 없다(코드로 막음)."""

from __future__ import annotations

from typing import Any

from ohbuba.errors import ToolError
from ohbuba.kernel.work_contract import (
    MIN_SEEDED,
    PLAN_MIN_TOOL_USES,
    REQUIREMENT_EXAMPLE,
    extract_deliverables,
    is_short_followup,
    is_simple_run_request,
    parse_requirements,
)
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description


class PlanSet:
    name = "plan_set"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "goal": {"type": "string"},
            "steps": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 12},
            "completed_steps": {"type": "integer", "minimum": 0},
            "requirements": {"type": "array", "items": {"type": "string"}},
            "grant_proposal": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["goal", "steps"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        actions = env.actions
        if actions is None:
            raise ToolError("계획을 저장할 수 없음", "이 환경에는 계획 저장소가 없습니다.", "계획 없이 진행하세요.")
        # 바로 답하는 경로 차단: 이번 요청에서 다른 도구를 한 번도 쓰지 않았다면 계획은 필요 없다.
        # 예외(2F-32): 제출물 추출(2F-20)로 항목이 기준(MIN_SEEDED) 이상 뽑힌 큰 요청은 첫 호출부터 계획을 세울 수 있다
        turn_message = str(getattr(actions, "turn_message", "") or "")
        big_request = len(extract_deliverables(turn_message)) >= MIN_SEEDED
        if actions.tool_uses_this_turn == 0 and not big_request:
            raise ToolError(
                "plan_set을 지금은 쓸 수 없음",
                "이번 요청에서 아직 다른 도구를 쓰지 않았습니다. 바로 답할 수 있는 요청에는 계획을 만들지 않습니다.",
                "먼저 files_read나 files_search로 필요한 정보를 확인한 뒤, 여러 단계가 필요할 때만 계획을 세우세요.",
            )
        # 코드 문 좁히기(2F-24): 도구 호출이 3회 미만인 단순 요청에서는 계획을 만들지 않는다.
        # 예외: 이미 계획·요구사항이 있는 세션의 갱신, 제출물 추출(2F-20)로 항목 3개 이상이 뽑힌 요청
        existing = bool(getattr(actions, "has_plan_or_requirements", False))
        seeded_many = int(getattr(actions, "requirements_count", 0) or 0) >= MIN_SEEDED
        simple = is_simple_run_request(turn_message)
        if actions.tool_uses_this_turn < PLAN_MIN_TOOL_USES and simple and not existing and not seeded_many:
            raise ToolError(
                "plan_set을 지금은 쓸 수 없음",
                f"이번 요청의 도구 호출이 {actions.tool_uses_this_turn}회로 적어 계획이 필요 없는 단순 요청입니다.",
                "계획을 만들지 말고 바로 진행하세요.",
            )
        # 단계 상태만 갱신하는 호출(목표와 단계 구성이 현재 계획과 같음)은 토큰 상한에서 뺀다(긴 작업의 마지막 완료 표시가 막히지 않게)
        matches = getattr(actions, "plan_matches", None)
        status_only = callable(matches) and bool(matches(str(args["goal"]).strip(), [str(s).strip() for s in args["steps"]]))
        gate = getattr(actions, "step_gate", None)
        problem, advancing = gate(str(args["goal"]).strip(), [str(s).strip() for s in args["steps"]],
                                  args.get("completed_steps", 0)) if callable(gate) else (None, False)
        if problem:
            raise ToolError("완료 단계를 올릴 수 없음", problem, "단계를 실제로 한 뒤 하나씩 완료 표시하세요.")
        blocked = None if status_only else actions.plan_blocked_reason()
        if blocked:
            raise ToolError("plan_set 토큰 상한에 닿음", blocked, "계획을 더 고치지 말고 작업을 진행하세요.")
        if not advancing and actions.plan_calls_this_turn >= env.limits.plan_calls_per_turn:
            raise ToolError(
                "plan_set 호출 횟수 상한에 닿음",
                f"한 요청에서 {env.limits.plan_calls_per_turn}번까지만 호출할 수 있습니다.",
                "계획을 더 고치지 말고 작업을 진행하세요.",
            )
        steps = [s.strip() for s in args["steps"]]
        if not args["goal"].strip() or any(not s for s in steps):
            raise ToolError("계획에 빈 항목이 있음", "goal과 steps의 각 항목은 비어 있을 수 없습니다.", "채워서 다시 호출하세요.")
        completed = args.get("completed_steps", 0)
        if completed > len(steps):
            raise ToolError(
                "completed_steps가 단계 수보다 큼",
                f"단계는 {len(steps)}개인데 완료 {completed}개입니다.",
                "완료한 단계 수를 단계 수 이하로 고치세요.",
            )
        # 짧은 후속 요청(2F-24): 대조표를 다시 쓰지 않고 기존 상태만 보여 준다
        followup = existing and is_short_followup(str(getattr(actions, "turn_message", "") or ""))
        if followup and int(getattr(actions, "requirements_count", 0) or 0) > 0:
            status_text = getattr(actions, "requirements_status_text", lambda: "")()
            return ToolResult(True, "짧은 후속 요청이라 요구사항 대조표를 다시 쓰지 않았습니다. 기존 상태:\n" + status_text)
        reqs = None
        if "requirements" in args and args["requirements"] is not None:
            try:
                reqs = parse_requirements(args["requirements"])
            except ValueError as exc:
                raise ToolError("요구사항 목록 형식이 올바르지 않음", str(exc), f"항목 형식을 고쳐 다시 호출하세요. {REQUIREMENT_EXAMPLE}") from exc
        # 작업 도중 사용자가 방향을 바꿔 요구사항 목록을 새로 쓰면, 이전 목록에서 끝나지 않은 항목을
        # 완료 대조표에 열린 상태로 계속 보여 주기 위해 따로 기억한다(2F-29). 상태 자체는 바꾸지 않는다.
        session = getattr(getattr(actions, "_k", None), "_session", None)
        before = tuple(getattr(session, "general_requirements", ()) or ()) if session is not None else ()
        set_plan_fn = actions.set_plan
        try:
            set_plan_fn(args["goal"].strip(), steps, completed, requirements=reqs)
        except TypeError:
            set_plan_fn(args["goal"].strip(), steps, completed)
        if reqs is not None and session is not None and tuple(reqs) != before:
            user_turns = len(getattr(session, "user_texts", ()) or ())
            since = int(getattr(session, "requirements_user_turns", user_turns) or 0)
            carried = tuple(getattr(session, "carried_open_requirements", ()) or ())
            # 목록을 만든 뒤 사용자가 새 메시지를 보낸 경우(작업 도중 개입)에만 이전의 열린 항목을 이어 보여 준다
            if before and user_turns > since:
                current_texts = {r.text for r in reqs}
                kept: list[Any] = []
                seen = set(current_texts)
                for r in (*carried, *before):
                    if r.status != "done" and r.text not in seen:
                        kept.append(r)
                        seen.add(r.text)
                session.carried_open_requirements = tuple(kept)
            session.requirements_user_turns = user_turns
        notes = [f"계획을 저장했습니다(전체 {len(steps)}단계, 남은 {len(steps) - completed}단계)."]
        if reqs is not None:
            notes.append(f"요구사항 {len(reqs)}개 저장됨.")
        if args.get("grant_proposal"):
            propose = getattr(actions, "propose_plan_grant", None)
            if callable(propose):
                grant_note = propose(args["grant_proposal"])
                if grant_note:
                    notes.append(grant_note)
        return ToolResult(True, " ".join(notes))
