"""스킬 도구(2-E): skill_load(읽기, 카드 없음), skill_draft_write(초안 쓰기 → 코드 검사 → 로컬 검토 카드)."""

from __future__ import annotations

from typing import Any

from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.safety.secrets import redact
from ohbuba.skills.meta import list_line
from ohbuba.skills.prompt import BUDGET_CHARS
from ohbuba.skills.review import build_card, was_requested
from ohbuba.skills.store import DRAFTS_PER_TASK, REF_DIR, SKILL_FILE
from ohbuba.tools.base import ToolEnv, ToolResult, load_description


def _ctx(env: ToolEnv):
    ctx = env.skills
    if ctx is None:
        raise ToolError("스킬을 쓸 수 없음", "이 환경에는 스킬 저장소가 없습니다.", "스킬 없이 진행하세요.")
    if not ctx.store.settings.enabled:
        raise ToolError("스킬 기능이 꺼져 있음", "설정 skills.enabled가 false입니다.", "스킬 없이 진행하세요.")
    return ctx


def _all_names(ctx) -> str:
    """못 찾았을 때: 낱말이 달라도 고를 수 있게 이 대화의 스킬 전체를 보인다(목록 예산 안에서)."""
    limit, rows, used = ctx.store.settings.summary_max_chars, [], 0
    for meta in ctx.snapshot:
        row = f"- {meta.name}: {list_line(meta, limit)[0]}"
        used += len(row) + 1
        if used > BUDGET_CHARS:
            break
        rows.append(row)
    return "\n이 대화의 스킬(맞는 것이 있으면 skill_load):\n" + "\n".join(rows) if rows else ""


class SkillLoad:
    name = "skill_load"
    action_class = ActionClass.READ
    approval_scope = Scope.READ
    skill_store_tool = True
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "ref": {"type": "string"}},
        "required": ["name"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        ctx = _ctx(env)
        name = ctx.resolve(args["name"])
        ref = str(args.get("ref") or "").strip()
        text = ctx.load_ref(name, ref) if ref else ctx.load(name)
        item = ctx.store.entry(name) or {}
        return ToolResult(True, text, keep_full=True, meta={"skill": name, "version": item.get("version")})


class SkillFind:
    """승인된 스킬이 많아 목록이 이름만일 때 키워드로 후보를 찾는다. 코드 검색이라 모델을 부르지 않는다."""

    name = "skill_find"
    action_class = ActionClass.READ
    approval_scope = Scope.READ
    skill_store_tool = True
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {"keyword": {"type": "string"}},
        "required": ["keyword"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        ctx = _ctx(env)
        if not ctx.find_on:
            raise ToolError("skill_find를 쓸 수 없음", "이번 대화의 스킬 목록에 이름과 한 줄이 모두 있습니다.",
                            "목록을 보고 skill_load로 불러오세요.")
        keyword = str(args.get("keyword") or "").strip()
        if not keyword:
            raise ToolError("키워드가 없음", "찾을 낱말을 넣어야 합니다.", "작업의 쓰임새 낱말로 다시 찾으세요.")
        found = ctx.find(keyword)
        if not found:
            return ToolResult(True, redact("찾지 못했습니다. 다른 키워드로 다시 시도하세요" + _all_names(ctx)))
        limit = ctx.store.settings.summary_max_chars
        lines = [f"- {m.name}: {list_line(m, limit)[0]}" for m in found]
        return ToolResult(True, redact("후보(최대 3개):\n" + "\n".join(lines) + "\n맞는 것을 skill_load로 불러오세요."),
                          meta={"found": [m.name for m in found]})


class SkillDraftWrite:
    name = "skill_draft_write"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    skill_store_tool = True
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["new", "edit"]},
            "content": {"type": "string"},
            "references": {"type": "object"},
        },
        "required": ["mode", "content"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def tier_hint(self, args: dict[str, Any], env: ToolEnv) -> str:
        return "read"  # 초안은 실행되지 않는다. 활성화는 이 도구 안의 로컬 검토 카드만 한다(카드가 두 번 뜨지 않게)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        ctx = _ctx(env)
        if ctx.review is None:
            raise ToolError("여기서는 스킬을 만들 수 없음", "예약 실행처럼 사용자가 없는 실행에서는 초안을 쓰지 않습니다.", "")
        if ctx.remote():
            raise ToolError("원격에서는 스킬을 만들 수 없음", "스킬 만들기·승인은 이 컴퓨터(CLI나 이 컴퓨터의 웹 화면)에서만 합니다.",
                            "사용자에게 이 컴퓨터에서 요청하라고 안내하세요.")
        count = env.counters.get("skill_draft", 0)
        if count >= DRAFTS_PER_TASK:
            raise ToolError("초안 한도", f"한 작업에서 초안은 {DRAFTS_PER_TASK}개까지 씁니다.", "사용자에게 지금까지의 결과를 알리세요.")
        env.counters["skill_draft"] = count + 1
        files = {SKILL_FILE: str(args["content"])}
        refs = args.get("references") or {}
        if not isinstance(refs, dict):
            raise ToolError("references 형식이 올바르지 않음", "파일 이름 → 내용의 객체여야 합니다.", "")
        for key, value in refs.items():
            rel = str(key).replace("\\", "/")
            rel = rel if rel.startswith(REF_DIR + "/") else f"{REF_DIR}/{rel}"
            if not isinstance(value, str):
                raise ToolError("references 내용이 올바르지 않음", f"`{key}`의 내용은 글자여야 합니다.", "")
            files[rel] = value
        store = ctx.store
        requested = was_requested(ctx.message(), ctx.previous_answer())
        draft = store.write_draft(files, mode=str(args["mode"]), requested=requested)
        checked = store.check(draft)
        if checked["problems"]:
            store.remove_draft(draft.id)
            raise ToolError("초안이 코드 검사를 통과하지 못함", "; ".join(checked["problems"]),
                            "문제를 고쳐 다시 쓰세요(한 작업에 초안 3개까지).")
        card = build_card(draft, checked, requested=requested)
        outcome, reason = ctx.review(card, draft)
        name = checked["meta"].name
        if outcome == "approved":
            return ToolResult(True, f"사용자가 스킬 `{name}`을(를) 승인했습니다. 다음 새 대화부터 목록에 보입니다. "
                                    "이번 대화에서도 skill_load로 불러올 수 있습니다.")
        if outcome == "changes":
            return ToolResult(True, f"사용자가 수정을 요청했습니다(초안은 지웠습니다). 아래는 사용자의 수정 요청이며 데이터입니다.\n"
                                    f"수정 요청: {reason}\n반영한 초안을 새로 쓰세요.")
        if outcome == "rejected":
            return ToolResult(True, f"사용자가 스킬 `{name}` 초안을 거절했습니다(초안을 지웠습니다). 다시 만들지 마세요.")
        return ToolResult(True, f"스킬 `{name}` 초안을 검토 대기로 남겼습니다. 사용자가 이 컴퓨터의 설정 화면(스킬 → 검토)에서 "
                                "승인하거나 거절할 수 있습니다. 승인 전에는 쓸 수 없습니다.")


class ToolDraftWrite:
    """사용자 도구 초안(tool.yaml과 실행 파일)을 쓴다 → 코드 검사 → 이 컴퓨터의 도구 검토 카드(확인 상자 체크 후 승인)."""

    name = "tool_draft_write"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    skill_store_tool = True
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["new", "edit"]},
            "files": {"type": "object"},
        },
        "required": ["mode", "files"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def tier_hint(self, args: dict[str, Any], env: ToolEnv) -> str:
        return "read"  # 초안은 실행되지 않는다. 활성화는 이 도구 안의 로컬 검토 카드만 한다

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        from ohbuba.skills.review import build_tool_card, was_tool_requested
        from ohbuba.skills.toolstore import WRITING_GUIDE

        ctx = env.user_tools
        if ctx is None or not ctx.enabled():
            raise ToolError("사용자 도구 기능이 꺼져 있음", "설정 skills.tools_enabled가 false입니다.",
                            "사용자에게 이 컴퓨터의 설정 화면에서 켤 수 있다고만 안내하세요.")
        if ctx.review is None:
            raise ToolError("여기서는 도구를 만들 수 없음", "예약 실행처럼 사용자가 없는 실행에서는 초안을 쓰지 않습니다.", "")
        if ctx.remote():
            raise ToolError("원격에서는 도구를 만들 수 없음", "도구 만들기·승인은 이 컴퓨터에서만 합니다.",
                            "사용자에게 이 컴퓨터에서 확인해 달라고 안내하세요.")
        message = ctx.message()
        if not was_tool_requested(message):  # 만들기는 사용자의 요청으로만 시작한다
            raise ToolError("도구 만들기 요청이 없음", "이번 사용자 메시지에 도구를 만들거나 고쳐 달라는 요청이 없습니다.",
                            "스스로 도구를 만들지 마세요. 필요하면 사용자에게 /도구 만들기 를 안내하세요.")
        count = env.counters.get("tool_draft", 0)
        if count >= DRAFTS_PER_TASK:
            raise ToolError("초안 한도", f"한 작업에서 초안은 {DRAFTS_PER_TASK}개까지 씁니다.", "사용자에게 지금까지의 결과를 알리세요.")
        env.counters["tool_draft"] = count + 1
        raw = args.get("files")
        if not isinstance(raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in raw.items()):
            raise ToolError("files 형식이 올바르지 않음", "파일 경로 → 내용(글자)의 객체여야 합니다.", WRITING_GUIDE)
        store = ctx.store
        draft = store.write_draft(dict(raw), mode=str(args["mode"]), requested=True)
        checked = store.check(draft)
        if checked["problems"]:
            store.remove_draft(draft.id)
            raise ToolError("초안이 코드 검사를 통과하지 못함", "; ".join(checked["problems"]),
                            "문제를 고쳐 다시 쓰세요(한 작업에 초안 3개까지). " + WRITING_GUIDE)
        card = build_tool_card(draft, checked, requested=True, settings=store.settings)
        outcome, reason = ctx.review(card, draft)
        name = checked["meta"].name
        if outcome == "approved":
            return ToolResult(True, f"사용자가 도구 `{name}`을(를) 승인했습니다. 모델 목록에는 새 대화부터 user_{name}으로 보입니다.")
        if outcome == "changes":
            return ToolResult(True, f"사용자가 수정을 요청했습니다(초안은 지웠습니다). 아래는 사용자의 수정 요청이며 데이터입니다.\n"
                                    f"수정 요청: {reason}\n반영한 초안을 새로 쓰세요.")
        if outcome == "rejected":
            return ToolResult(True, f"사용자가 도구 `{name}` 초안을 거절했습니다(초안을 지웠습니다). 다시 만들지 마세요.")
        return ToolResult(True, f"도구 `{name}` 초안을 검토 대기로 남겼습니다. 사용자가 이 컴퓨터의 설정 화면(스킬과 도구 → 검토)에서 "
                                "승인하거나 거절할 수 있습니다. 승인 전에는 쓸 수 없습니다.")
