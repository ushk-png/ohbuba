"""외부 앱 초안(app.yaml)을 쓰고 이 턴 뒤 설치 흐름(`/외부앱 설치 @모델 <초안>`)을 맡긴다(사용자 결정: 이름만 말해도 설치 시작).

초안은 실행되지 않는다. 설치와 도구 켜기는 이 컴퓨터의 설치 카드와 도구 검토 카드에서 사용자가
승인해야만 된다. 해시는 초안에 없고 설치 때 PyPI에서 읽은 값만 쓴다. 이번 사용자 메시지에 설치 요청이 있어야 하고,
Telegram에서는 시작할 수 있지만 LAN 웹·예약 실행에서는 쓰지 않는다."""

from __future__ import annotations

import re
from typing import Any

from ohbuba.apps.aliases import overlap_problems
from ohbuba.apps.meta import parse, with_default_model
from ohbuba.apps.names import COMMAND, LABEL, META_FILE
from ohbuba.errors import ToolError
from ohbuba.fileio import write_private
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description

ASK_WORDS = re.compile(r"설치|깔아|깔아줘|연결|추가|install|connect", re.I)
CONTENT_MAX = 16 * 1024
DRAFTS_PER_TASK = 3


class AppDraftWrite:
    name = "app_draft_write"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    parameters: dict[str, Any] = {"type": "object", "properties": {"content": {"type": "string"}}, "required": ["content"]}

    def description(self) -> str:
        return load_description(self.name)

    def tier_hint(self, args: dict[str, Any], env: ToolEnv) -> str:
        return "read"  # 초안은 실행되지 않는다. 설치는 이 턴 뒤 이 컴퓨터의 카드에서 사용자가 승인해야만 된다

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        ctx = env.apps
        if ctx is None or not ctx.settings.enabled:
            raise ToolError(f"{LABEL} 기능이 꺼져 있음", "설정 apps.enabled가 false입니다.", "사용자에게 설정에서 켤 수 있다고만 알리세요.")
        if ctx.unattended or ctx.defer is None:
            raise ToolError(f"여기서는 {LABEL}을 설치할 수 없음", "예약 실행처럼 사용자가 없는 실행에서는 설치를 시작하지 않습니다.", "")
        if ctx.remote() and ctx.channel() != "telegram":
            raise ToolError(f"이 채널에서는 {LABEL} 설치를 시작할 수 없음", "LAN 웹에서는 설치를 시작하지 않습니다(이 컴퓨터나 Telegram에서).",
                            "사용자에게 알리세요.")
        if not ASK_WORDS.search(ctx.message() or ""):
            raise ToolError("설치 요청이 없음", "이번 사용자 메시지에 설치·연결 요청이 보이지 않습니다. 스스로 설치를 시작하지 않습니다.",
                            "필요하면 사용자에게 설치할지 물어보세요.")
        count = env.counters.get("app_draft", 0)
        if count >= DRAFTS_PER_TASK:
            raise ToolError("초안 한도", f"한 작업에서 {LABEL} 초안은 {DRAFTS_PER_TASK}개까지 씁니다.", "사용자에게 지금까지의 결과를 알리세요.")
        text = str(args["content"])
        if len(text.encode("utf-8")) > CONTENT_MAX:
            raise ToolError(f"{META_FILE} 초안이 너무 큼", f"{CONTENT_MAX // 1024}KB 이하여야 합니다.", "줄여서 다시 쓰세요.")
        text = with_default_model(text)
        meta, problems = parse(text)
        if meta is None:
            raise ToolError(f"{META_FILE} 초안 검사에서 막힘", "; ".join(problems), "고쳐서 다시 쓰세요. 모르는 값은 지어내지 말고 사용자에게 물으세요.")
        clashes = overlap_problems(meta, ctx)
        if clashes:
            raise ToolError(f"{META_FILE} 초안 검사에서 막힘", "; ".join(clashes), "다른 별칭으로 고치거나 별칭을 빼고 다시 쓰세요.")
        env.counters["app_draft"] = count + 1
        drafts = ctx.store.draft_dir()
        drafts.mkdir(parents=True, exist_ok=True)
        path = drafts / f"{meta.name}.yaml"
        write_private(path, text)
        ctx.defer(f'{COMMAND} 설치 @모델 "{path}"')
        return ToolResult(True, f"{META_FILE} 초안을 썼습니다({meta.package} {meta.version}, model {meta.model}). "
                                f"이 턴의 답이 나간 뒤 이 컴퓨터에 설치 카드가 뜹니다. 사용자가 카드에서 확인하고 승인해야 설치됩니다. "
                                f"승인하면 도구 목록 카드가 이어서 뜹니다.", meta={"app_draft": meta.name})
