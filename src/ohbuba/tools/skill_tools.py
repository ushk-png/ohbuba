"""스킬 도구(2-E): skill_load(읽기, 카드 없음), skill_draft_write(초안 쓰기 → 코드 검사 → 로컬 검토 카드)."""

from __future__ import annotations

from typing import Any

from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.skills.prompt import load_text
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


class SkillLoad:
    name = "skill_load"
    action_class = ActionClass.READ
    approval_scope = Scope.READ
    skill_store_tool = True
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        ctx = _ctx(env)
        store = ctx.store
        name = str(args["name"]).strip()
        if ctx.allowed is not None and name not in ctx.allowed:
            raise ToolError("이 실행에서 쓸 수 없는 스킬", f"`{name}`은(는) 이 예약에 지정되지 않았습니다.",
                            "지정된 스킬 없이 진행하세요.")
        item = store.entry(name)
        if item is None:
            raise ToolError("스킬이 없음", f"`{name}`이라는 승인된 스킬이 없습니다.", "목록에 있는 이름만 쓰세요.")
        if not item.get("enabled"):
            raise ToolError("꺼진 스킬", f"`{name}`은(는) 꺼져 있습니다.", "사용자에게 켜 달라고 하거나 스킬 없이 진행하세요.")
        if name in ctx.loaded:
            return ToolResult(True, f"스킬 `{name}`은(는) 이번 대화에서 이미 불러왔습니다. 위의 지침을 그대로 쓰세요.")
        limit = store.settings.max_loaded_per_conversation
        if len(ctx.loaded) >= limit:
            raise ToolError("불러오기 한도", f"한 대화에서 스킬은 {limit}개까지 불러옵니다.", "이미 불러온 스킬로 진행하세요.")
        if not store.verify(name):  # 승인 때 해시와 다르면 거부하고 끈 뒤 알린다
            ctx.mismatches.append(name)
            raise ToolError("승인한 내용과 다른 스킬", f"`{name}`의 내용이 승인 때와 달라 꺼 두었습니다.",
                            "스킬 없이 진행하고, 사용자에게 이 컴퓨터에서 다시 검토하라고 알리세요.")
        files = store.active_files(name)
        meta = store.read_meta(name)
        body = meta.body if meta is not None else files.get(SKILL_FILE, "")
        refs = {k: v for k, v in files.items() if k.startswith(REF_DIR + "/")}
        ctx.loaded.append(name)
        store.note_use(name)
        return ToolResult(True, load_text(name, item.get("version"), body, refs), keep_full=True,
                          meta={"skill": name, "version": item.get("version")})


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
