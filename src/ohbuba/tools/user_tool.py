"""사용자 도구를 모델에게 보이는 도구로 감싼다(2-E 도구). 모델이 부르는 이름은 `user_<이름>`이다.

목록(이름·설명·스키마)은 대화를 시작할 때 고정한다(커널이 만든다). 대화 중에 끄거나 해시가 달라진 도구는
호출할 때마다 대조해 실행하지 않는다. 위험은 선언이 아니라 코드가 계산한 실효 위험(skills.toolrisk)으로 게이트에 넘긴다."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass, ActionPreview
from ohbuba.safety.scope import Scope
from ohbuba.skills import executor, opencode_runner, toolrisk
from ohbuba.skills.toolmeta import ACCESS_LABELS, RISK_LABELS, TOOL_PREFIX, ToolMeta
from ohbuba.skills.toolstore import NO_SANDBOX, ToolStore
from ohbuba.tools.base import ToolEnv, ToolResult

TIER_SCOPE = {"read": Scope.READ, "medium": Scope.REVERSIBLE, "high": Scope.IRREVERSIBLE}


@dataclass
class ToolContext:
    """사용자 도구 실행 상태. 예약 실행은 `allowed`(지정한 도구만)와 `unattended`를 쓴다."""

    store: ToolStore
    allowed: frozenset[str] | None = None
    unattended: bool = False
    log: Any = None  # safety.approvallog.ApprovalLog
    listed: tuple[str, ...] = ()  # 이번 대화의 목록(고정)
    snapshot: dict[str, str] = field(default_factory=dict)  # 이름 → 목록을 만들 때의 해시
    remote: Callable[[], bool] = lambda: False
    review: Callable[..., tuple[str, str]] | None = None  # 도구 검토 카드(무인 실행이면 None)
    message: Callable[[], str] = lambda: ""

    def enabled(self) -> bool:
        return bool(self.store.settings.tools_enabled)


def _word_in(word: str, text: str) -> bool:
    return re.search(r"(?<![A-Za-z0-9_-])" + re.escape(word) + r"(?![A-Za-z0-9_-])", text) is not None


class UserTool:
    action_class = ActionClass.WORKSPACE_WRITE
    external_source = True
    user_tool = True

    def __init__(self, meta: ToolMeta, entry: dict[str, Any], ctx: ToolContext) -> None:
        self.meta = meta
        self.ctx = ctx
        self.tool_name = meta.name
        self.name = TOOL_PREFIX + meta.name
        self.version = entry.get("version")
        self.hash = str(entry.get("hash") or "")
        self.read_confirmed = bool(entry.get("read_confirmed"))
        self.parameters = meta.schema()
        self.sensitive_params = tuple(self.parameters["properties"])  # 모든 인자를 외부 글 문장 검사에 넘긴다(외부 앱 도구와 같음)
        self.definition_tier = toolrisk.definition_tier(meta, read_confirmed=self.read_confirmed)
        self.approval_scope = TIER_SCOPE[self.definition_tier].value
        self.path_params = tuple(p.name for p in meta.path_params)
        self.path_access_labels = {p.name: ACCESS_LABELS[p.access] for p in meta.path_params}

    def description(self) -> str:
        return self.meta.model_description()

    # ------------------------------------------------------------ 게이트 훅
    def _tier(self, args: dict[str, Any], env: ToolEnv) -> tuple[str, list[toolrisk.PathJudgement]]:
        return toolrisk.call_tier(self.meta, args, read_confirmed=self.read_confirmed,
                                  workspace=env.workspace.original_root.as_posix(), workspace_in_git=env.workspace.in_git())

    def tier_hint(self, args: dict[str, Any], env: ToolEnv) -> str:
        return self._tier(args, env)[0]

    def call_risk(self, args: dict[str, Any], env: ToolEnv) -> str | None:
        return "high" if self._tier(args, env)[0] == "high" else None

    def force_card(self, args: dict[str, Any], env: ToolEnv) -> bool:
        """작업 공간 밖 경로는 사용자가 시킨 것이어도 경고 카드를 띄운다."""
        return any(j.outside for j in self._tier(args, env)[1])

    def origin_basis(self, args: dict[str, Any], text: str) -> str | None:
        """이번 사용자 메시지에 도구 이름과 모든 경로 인자가 글자 그대로 있으면 근거 글자."""
        if not (_word_in(self.name, text) or _word_in(self.tool_name, text)):
            return None
        paths = [str(args[p]) for p in self.path_params if isinstance(args.get(p), str) and args.get(p)]
        if any(p not in text for p in paths):
            return None
        return " ".join([self.tool_name, *paths])

    def rule_match(self, args: dict[str, Any]) -> str:
        """허용 규칙 열쇠: 정확히 같은 인자 + 도구 해시(버전이 바뀌면 맞지 않는다)."""
        return json.dumps(args, ensure_ascii=False, sort_keys=True) + "#" + self.hash[:12]

    def precheck(self, args: dict[str, Any], env: ToolEnv, *, remote: bool = False,
                 allowed_scopes: frozenset[str] | None = None) -> None:
        """카드 없이 거부할 것: 원격·예약에서 쓸 수 없는 도구, 쓸 수 없는 인자 값."""
        ctx = self.ctx
        executor.check_values(self.meta, args)
        if self.meta.runner and (remote or ctx.remote() or ctx.unattended or allowed_scopes is not None):
            raise ToolError(f"{self.name}은(는) 이 컴퓨터에서 직접 요청할 때만 실행함",
                            "코딩 에이전트 실행기는 원격 채널과 예약 실행에서는 쓰지 않습니다(도구 정의나 설정으로 풀 수 없음).",
                            "이 컴퓨터에서 요청해 달라고 안내하세요. 재시도하지 마세요.")
        tier = self._tier(args, env)[0]
        settings = ctx.store.settings
        if (remote or ctx.remote()) and not settings.tools_remote_any:  # 사용자 결정: 기본은 원격에서도 모든 도구
            if not self.meta.remote_ok or tier == "high":
                raise ToolError(f"{self.name}은(는) 원격에서 쓸 수 없음",
                                "Telegram에서는 remote_ok: true이고 실효 위험이 중위험 이하인 도구만 씁니다.",
                                "이 컴퓨터에서 확인해 주세요. 재시도하지 마세요.")
        if ctx.unattended or allowed_scopes is not None:
            if not self.meta.schedule_ok and not settings.tools_schedule_any:
                raise ToolError(f"{self.name}은(는) 예약 실행에서 쓸 수 없음", "schedule_ok: true인 도구만 예약 실행에서 씁니다.",
                                "도구 없이 진행하세요.")
            if allowed_scopes is not None and TIER_SCOPE[tier].value not in allowed_scopes:
                raise ToolError(f"{self.name}은(는) 이 예약의 승인 범위 밖",
                                f"실효 위험 {RISK_LABELS[tier]}은(는) 예약을 만들 때 허용한 범위에 없습니다.",
                                "도구 없이 진행하세요.")

    def preview(self, args: dict[str, Any], env: ToolEnv) -> ActionPreview:
        tier, judged = self._tier(args, env)
        argv = executor.build_argv(self.meta, args, self.ctx.store.active_dir(self.tool_name))
        lines = [f"user_{self.tool_name} v{self.version} · 실효 위험 {RISK_LABELS[tier]}"
                 f"(선언 {RISK_LABELS[self.meta.risk]}{', 읽기 확인함' if self.read_confirmed else ''})"]
        lines += [f"- {j.why}" + (" · 작업 공간 밖" if j.outside else "") for j in judged]
        if self.meta.runner:
            lines.append("- OpenCode 코딩 에이전트: 작업 폴더에서 새 브랜치를 만들어 실행합니다. 모델 요청은 어부바 릴레이로만 나가며 "
                         "비용은 어부바 합계에 들어갑니다. 작업 폴더 제한은 검사일 뿐 차단이 아닙니다(샌드박스 없음).")
        warning = None
        if any(j.outside for j in judged):
            warning = "작업 공간 밖의 경로를 다룹니다."
        elif tier == "high":
            warning = "고위험 도구 호출입니다. 되돌릴 수 없을 수 있습니다."
        return ActionPreview(command_text=" ".join(argv), impact="\n".join(lines),
                             reversible="알 수 없음(도구 코드에 따라 다름)",
                             reason=f"코드가 본 사실: 승인된 사용자 도구 실행. {NO_SANDBOX}", warning=warning)

    # ------------------------------------------------------------ 실행
    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        ctx = self.ctx
        store = ctx.store
        if not ctx.enabled():
            raise ToolError("사용자 도구가 꺼져 있음", "설정 skills.tools_enabled가 false입니다.", "도구 없이 진행하세요.")
        if ctx.allowed is not None and self.tool_name not in ctx.allowed:
            raise ToolError("이 실행에서 쓸 수 없는 도구", f"`{self.tool_name}`은(는) 이 예약에 지정되지 않았습니다.", "")
        item = store.entry(self.tool_name)
        if item is None or not item.get("enabled"):
            raise ToolError(f"{self.name}이(가) 꺼져 있음", "대화 중에 꺼졌거나 지워진 도구는 실행하지 않습니다.",
                            "도구 없이 진행하세요. 다시 켜는 것은 사용자가 직접 합니다.")
        if not store.verify(self.tool_name):  # 호출할 때마다 해시 대조. 다르면 끄고 알린다
            raise ToolError(f"{self.name}이(가) 승인한 내용과 달라졌습니다",
                            "도구 폴더의 파일이 승인 때와 달라 꺼 두었고 실행하지 않았습니다.",
                            "사용자에게 알리세요. 다시 검토나 되돌리기는 사용자가 이 컴퓨터에서 합니다.")
        if item.get("hash") != self.hash:
            raise ToolError(f"{self.name}이(가) 이 대화를 시작한 뒤 바뀌었음",
                            "목록은 대화를 시작할 때 고정됩니다. 바뀐 도구는 이번 대화에서 실행하지 않습니다.",
                            "사용자에게 새 대화를 열어 달라고 하세요.")
        tier = self._tier(args, env)[0]
        cwd = env.workspace.primary
        try:
            if self.meta.runner:
                outcome = opencode_runner.run(self.meta, args, tool_dir=store.active_dir(self.tool_name), apps=env.apps,
                                              output_max_kb=store.settings.tool_output_max_kb)
            else:
                outcome = executor.run(self.meta, args, tool_dir=store.active_dir(self.tool_name), cwd=cwd,
                                       tmp_dir=cwd / ".ohbuba" / "tmp", output_max_kb=store.settings.tool_output_max_kb)
        except ToolError:
            store.note_fail(self.tool_name)
            self._log(args, tier, None, 0.0, "실패", False)
            raise
        store.verify(self.tool_name)  # 실행 중에 도구가 자기 폴더를 바꿨으면 여기서 꺼지고 알림이 붙는다
        ok = outcome.exit_code == 0 and not outcome.timed_out
        store.note_use(self.tool_name)
        if not ok:
            store.note_fail(self.tool_name)
        self._log(args, tier, outcome.exit_code, outcome.seconds, outcome.status, outcome.truncated)
        return ToolResult(ok, outcome.for_model(self.tool_name), keep_full=not ok, truncated=True,
                          meta={"user_tool": self.tool_name, "exit_code": outcome.exit_code})

    def _log(self, args: dict[str, Any], tier: str, code: int | None, seconds: float, result: str, cut: bool) -> None:
        log = self.ctx.log
        if log is None:
            return
        try:
            log.write(tool="tool.run", target=f"{self.tool_name} v{self.version} {self.hash[:12]}",
                      tier=RISK_LABELS[tier], source="판정 안 함", result=result,
                      channel="schedule" if self.ctx.unattended else ("remote" if self.ctx.remote() else "local"),
                      args=json.dumps(args, ensure_ascii=False, sort_keys=True),
                      extra={"version": self.version, "hash": self.hash[:12], "exit_code": code,
                             "seconds": round(seconds, 2), "truncated": cut})
        except Exception:  # noqa: BLE001 - 기록 실패가 실행 결과를 바꾸지 않는다
            pass


def build_user_tools(ctx: ToolContext) -> list[UserTool]:
    """대화를 시작할 때 부른다: 켜져 있고 해시가 맞는 도구(예약이면 지정한 것만). tools_enabled가 꺼져 있으면 빈 목록."""
    ctx.listed, ctx.snapshot = (), {}
    if not ctx.enabled():
        return []
    out: list[UserTool] = []
    for item, meta in ctx.store.listed():
        if ctx.allowed is not None and item["name"] not in ctx.allowed:
            continue
        if ctx.unattended and not meta.schedule_ok and not ctx.store.settings.tools_schedule_any:
            continue
        out.append(UserTool(meta, item, ctx))
    ctx.listed = tuple(t.tool_name for t in out)
    ctx.snapshot = {t.tool_name: t.hash for t in out}
    return out
