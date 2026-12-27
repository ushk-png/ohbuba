"""도구 인터페이스, 인자 검사, 도구 실행 레지스트리."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from importlib import resources
from typing import Any, Protocol

from ohbuba.config import Config
from ohbuba.errors import ToolError
from ohbuba.safety.actions import needs_individual_approval, validate_declaration
from ohbuba.safety.approval import Grant
from ohbuba.tools.state import ArtifactLog, ReadCache
from ohbuba.tools.truncate import truncate_text
from ohbuba.tools.workspace import Workspace


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    text: str
    keep_full: bool = False  # 오류, 스택, 실패한 명령의 출력은 자르지 않는다
    truncated: bool = False  # 도구가 이미 스스로 잘랐음
    meta: dict[str, Any] = field(default_factory=dict)  # kernel이 기록에 쓰는 값(예: reread)
    tool_error: bool = False  # 명령이 실패한 것이 아니라 도구가 오류(ToolError)로 멈췄다(사용자 거절이 아니다)


@dataclass(frozen=True)
class ToolLimits:
    output_max_chars: int = 8000
    output_max_lines: int = 200
    search_max_results: int = 50
    shell_timeout_sec: int = 120
    shell_timeout_max_sec: int = 600
    plan_calls_per_turn: int = 3
    search_max_calls: int = 3  # session_search 호출 한도(요청당)
    search_max_tokens: int = 1500  # session_search가 한 번에 돌려주는 토큰 상한
    screen_capture_max: int = 20  # 한 번의 실행에서 찍을 수 있는 화면 수(safety.screen_capture_max)
    # 푸시 사전 검사(A2, 보호 설정 safety.push.*): 허용 원격 목록이 비면 항상 카드
    push_allowed_remotes: tuple[str, ...] = ()
    push_protected_branches: tuple[str, ...] = ("main", "master", "trunk", "develop")
    push_max_added_bytes: int = 1_048_576  # 이번 푸시의 추가된 줄 합계 상한(넘으면 검사 대신 카드)

    @classmethod
    def from_config(cls, config: Config) -> ToolLimits:
        # 푸시 설정은 푸시 도구 모듈이 읽는다(순환 import를 피해 여기서 부른다)
        from ohbuba.tools.git_push import push_limits

        ctx = config.raw["context"]
        return cls(
            output_max_chars=int(ctx["tool_output_max_chars"]),
            output_max_lines=int(ctx["tool_output_max_lines"]),
            search_max_results=config.limit("search_max_results"),
            shell_timeout_sec=config.limit("shell_timeout_sec"),
            shell_timeout_max_sec=config.limit("shell_timeout_max_sec"),
            plan_calls_per_turn=config.limit("plan_calls_per_turn"),
            search_max_calls=max(1, int(config.raw["memory"]["search_max_calls_per_request"])),
            search_max_tokens=max(100, int(config.raw["memory"]["search_max_tokens"])),
            screen_capture_max=max(1, int((config.raw.get("safety") or {}).get("screen_capture_max", 20))),
            **push_limits(config.raw.get("safety") or {}),
        )


class Actions(Protocol):
    """도구가 kernel 상태(계획, 장부)를 바꾸는 유일한 통로. 구현은 kernel이 가진다."""

    @property
    def tool_uses_this_turn(self) -> int: ...

    @property
    def plan_calls_this_turn(self) -> int: ...

    def set_plan(self, goal: str, steps: list[str], completed: int) -> None: ...

    def plan_matches(self, goal: str, steps: list[str]) -> bool: ...

    def plan_blocked_reason(self) -> str | None: ...

    def ledger_record(self, kind: str, text: str, quote: str | None) -> str: ...


@dataclass
class ToolEnv:
    workspace: Workspace
    limits: ToolLimits = field(default_factory=ToolLimits)
    read_cache: ReadCache = field(default_factory=ReadCache)
    artifacts: ArtifactLog = field(default_factory=ArtifactLog)
    actions: Actions | None = None
    session_id: str = ""
    grant: Grant | None = None  # 게이트가 이번 호출에 내준 승인 증표
    outside_ok: bool = False  # 사용자가 승인한 작업 공간 밖 읽기
    approved_risks: frozenset[str] = frozenset()  # 사용자가 카드에서 확인한 경고 종류(예: private_address)
    session_log: Any = None  # 세션 기록 색인(sessionlog.SessionLog)
    memory: Any = None  # 기억 관리자(memory.manager.MemoryManager)
    knowhow: Any = None  # 노하우 저장 상태(tools.knowhow_tool.KnowhowContext)
    failures: list[dict[str, str]] = field(default_factory=list)  # 이 대화의 최근 도구 실패 모양(노하우를 묶는 데 쓴다)
    user_texts: list[str] = field(default_factory=list)  # 사용자가 실제로 쓴 메시지(기억 증거 인용의 기준)
    counters: dict[str, int] = field(default_factory=dict)  # 요청(턴)마다 0으로 돌아가는 도구별 호출 횟수
    backup: Any = None  # 비git 폴더 편집 백업 보관소(safety.backup.BackupStore)
    skills: Any = None  # 스킬 실행 상태(skills.runtime.SkillContext). 없으면 스킬 도구가 쓸 수 없다고 답한다
    user_tools: Any = None  # 사용자 도구 실행 상태(tools.user_tool.ToolContext). 도구 초안·목록 명령이 쓴다
    apps: Any = None  # 외부 앱 실행 상태(apps.runtime.AppContext). 외부 앱 초안 도구가 쓴다
    workbench_external: bool = False  # 작업대 붙여넣기 요약(외부 글)을 본 턴인가(커널이 강제로 표시)
    conversation_id: str = ""  # 지금 대화 번호(작업카드를 대화에 연결할 때 쓴다. 커널이 턴마다 채운다)
    on_move_batch: Any = None  # 파일 이동 목록을 옮기기 전에 보이는 화면(5단계 다). 없으면 도구 결과로만 알린다
    user_request: str = ""  # 이번 턴에 사용자가 직접 쓴 글(작업카드 "내가 요청한 것". 커널만 채우고 도구 인자로는 못 받는다)


class Tool(Protocol):
    name: str
    parameters: dict[str, Any]

    def description(self) -> str: ...

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult: ...


def tool_error_text(exc: ToolError, *, approved: bool = False) -> str:
    """도구 자체 오류를 모델에게 알린다. 사용자 거절과 구분하려고 '거절'이라는 말을 쓰지 않는다."""
    head = "승인됨, 실행 중 오류" if approved else "도구 오류"
    return f"오류: {head} — {exc.what}\n이유: {exc.why}\n다음: {exc.next_step}"


def load_description(name: str) -> str:
    return (
        resources.files("ohbuba.tools")
        .joinpath("descriptions", f"{name}.md")
        .read_text(encoding="utf-8")
        .strip()
    )


def definition(tool: Tool) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description(),
            "parameters": tool.parameters,
        },
    }


def definitions_hash(defs: list[dict[str, Any]]) -> str:
    """도구 목록의 해시. 세션 중에 바뀌면 캐시가 깨지므로 시작할 때 저장해 두고 대조한다."""
    blob = json.dumps(defs, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _type_ok(spec: dict[str, Any], value: Any) -> bool:
    kind = spec["type"]
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "number":  # 사용자 도구의 실수 인자(정수도 받는다)
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "object":  # 말 명령 도구의 args(레지스트리 스키마로 따로 검사한다)
        return isinstance(value, dict)
    if kind == "array":  # 항목 형식이 없으면 문자열 배열(1단계 도구). 작업카드 suggest는 정수 배열
        item = {"type": (spec.get("items") or {}).get("type", "string")}
        return isinstance(value, list) and all(_type_ok(item, v) for v in value)
    raise ValueError(f"지원하지 않는 스키마 형식: {kind}")


def validate_args(tool_name: str, schema: dict[str, Any], args: Any) -> dict[str, Any]:
    """실행 전에 인자를 검사한다. 무엇이 틀렸는지 담아 ToolError로 돌려준다."""
    if not isinstance(args, dict):
        raise ToolError(
            f"{tool_name}의 인자가 객체가 아님",
            f"{type(args).__name__} 형식으로 왔습니다.",
            '인자를 JSON 객체({"이름": 값})로 다시 보내세요.',
        )
    props: dict[str, Any] = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in args:
            raise ToolError(
                f"{tool_name}에 필수 인자 `{key}`가 없음",
                f"필수 인자: {', '.join(schema.get('required', []))}",
                f"`{key}`를 채워 다시 호출하세요.",
            )
    for key, value in args.items():
        if key not in props:
            raise ToolError(
                f"{tool_name}에 알 수 없는 인자 `{key}`",
                f"허용된 인자: {', '.join(props)}",
                "허용된 인자만 써서 다시 호출하세요.",
            )
        spec = props[key]
        if not _type_ok(spec, value):
            raise ToolError(
                f"{tool_name}의 `{key}` 형식이 틀림",
                f"{spec['type']}이어야 하는데 {type(value).__name__} 값({value!r})이 왔습니다.",
                f"`{key}`를 {spec['type']}로 고쳐 다시 호출하세요.",
            )
        if "enum" in spec and value not in spec["enum"]:
            raise ToolError(
                f"{tool_name}의 `{key}` 값이 허용 목록에 없음",
                f"허용된 값: {', '.join(map(str, spec['enum']))} (받은 값: {value!r})",
                f"`{key}`를 허용된 값 중 하나로 고쳐 다시 호출하세요.",
            )
        if spec["type"] == "integer":
            if "minimum" in spec and value < spec["minimum"]:
                raise ToolError(
                    f"{tool_name}의 `{key}` 값이 범위 밖",
                    f"{spec['minimum']} 이상이어야 하는데 {value}입니다.",
                    f"`{key}`를 {spec['minimum']} 이상으로 고쳐 다시 호출하세요.",
                )
            if "maximum" in spec and value > spec["maximum"]:
                raise ToolError(
                    f"{tool_name}의 `{key}` 값이 범위 밖",
                    f"{spec['maximum']} 이하여야 하는데 {value}입니다.",
                    f"`{key}`를 {spec['maximum']} 이하로 고쳐 다시 호출하세요.",
                )
        if spec["type"] == "array":
            low, high = spec.get("minItems", 0), spec.get("maxItems")
            if len(value) < low or (high is not None and len(value) > high):
                raise ToolError(
                    f"{tool_name}의 `{key}` 항목 수가 범위 밖",
                    f"{low}~{high if high is not None else '제한 없음'}개여야 하는데 {len(value)}개입니다.",
                    f"`{key}`의 항목 수를 맞춰 다시 호출하세요.",
                )
    return args


@dataclass
class Prepared:
    """실행 전 단계까지 끝난 호출: 도구와 검사를 마친 인자."""

    tool: Tool
    name: str
    args: dict[str, Any]


class ToolRegistry:
    def __init__(self, tools: list[Tool]) -> None:
        for tool in tools:
            validate_declaration(tool)  # 분류 선언이 없으면 등록할 수 없다
        self._tools = {t.name: t for t in tools}

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def definitions(self) -> list[dict[str, Any]]:
        return [definition(t) for t in self._tools.values()]

    def with_extra(self, extra: list[Tool]) -> ToolRegistry:
        """기본 도구에 사용자 도구를 더한 새 목록(대화마다 만든다). 이름이 겹치면 기본 도구가 남는다."""
        return ToolRegistry([*self._tools.values(), *[t for t in extra if t.name not in self._tools]])

    def prepare(self, name: str, raw_arguments: str) -> Prepared:
        """도구를 찾고 인자를 파싱·검사한다. 실행은 하지 않는다. 문제가 있으면 ToolError."""
        tool = self._tools.get(name)
        if tool is None:
            raise ToolError(
                f"알 수 없는 도구: {name}",
                f"사용할 수 있는 도구: {', '.join(self._tools)}",
                "새로 승인하거나 켠 도구와 앱은 새 대화부터 보입니다. 사용자에게 새 대화를 시작해 달라고 알리세요."
                if name.startswith(("user_", "app_")) else "목록에 있는 도구만 호출하세요.",
            )
        try:
            args = json.loads(raw_arguments or "{}")
        except ValueError as exc:
            raise ToolError(
                f"{name}의 인자가 올바른 JSON이 아님", str(exc)[:120], "JSON 객체로 다시 호출하세요."
            ) from exc
        validate_args(name, tool.parameters, args)
        return Prepared(tool, name, args)

    def run_prepared(self, prepared: Prepared, env: ToolEnv) -> ToolResult:
        """검사를 마친 호출을 실행한다. 밖으로 나가거나 개별 승인이 필요한 도구는 승인 증표가 맞아야만 돈다.

        이 검사는 게이트와 별개의 마지막 방어선이라, 게이트를 건너뛰고 부르는 경로가 있어도 실행되지 않는다.
        긴 결과는 대화에 넣기 전에 앞부분만 남긴다. 오류와 실패한 명령은 자르지 않는다.
        """
        tool = prepared.tool
        try:
            if needs_individual_approval(tool) and (
                env.grant is None or not env.grant.matches(prepared.name, prepared.args)
            ):
                raise ToolError(
                    f"{prepared.name}을 승인 없이 실행할 수 없음",
                    "이 도구는 사용자의 승인(해시가 같은 증표)이 있어야만 실행됩니다.",
                    "재시도하지 말고, 사용자에게 승인이 필요하다고 알리세요.",
                )
            result = tool.run(prepared.args, env)
        except ToolError as exc:
            code = getattr(exc, "code", None)  # 실패 이유 코드(있으면 기록에 남긴다. 내용은 남기지 않는다)
            return ToolResult(ok=False, text=tool_error_text(exc, approved=env.grant is not None), keep_full=True,
                              tool_error=True, meta={"fail_reason": code} if isinstance(code, str) else {})
        if result.ok and not result.keep_full and not result.truncated:
            cut = truncate_text(
                result.text,
                max_chars=env.limits.output_max_chars,
                max_lines=env.limits.output_max_lines,
            )
            if cut.truncated:
                return ToolResult(True, cut.text, truncated=True, meta=result.meta)
        return result

    def execute(self, name: str, raw_arguments: str, env: ToolEnv) -> ToolResult:
        """prepare + run_prepared. 오류는 예외로 새지 않고 ToolResult(ok=False)로 돌려준다."""
        try:
            prepared = self.prepare(name, raw_arguments)
        except ToolError as exc:
            return ToolResult(ok=False, text=tool_error_text(exc), keep_full=True, tool_error=True)
        return self.run_prepared(prepared, env)
