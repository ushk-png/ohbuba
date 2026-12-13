"""도구 인터페이스, 인자 검사, 도구 실행 레지스트리."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from importlib import resources
from typing import Any, Protocol

from ohbuba.config import Config
from ohbuba.errors import ToolError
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


@dataclass(frozen=True)
class ToolLimits:
    output_max_chars: int = 8000
    output_max_lines: int = 200
    search_max_results: int = 50
    shell_timeout_sec: int = 120
    shell_timeout_max_sec: int = 600
    plan_calls_per_turn: int = 3

    @classmethod
    def from_config(cls, config: Config) -> ToolLimits:
        ctx = config.raw["context"]
        return cls(
            output_max_chars=int(ctx["tool_output_max_chars"]),
            output_max_lines=int(ctx["tool_output_max_lines"]),
            search_max_results=config.limit("search_max_results"),
            shell_timeout_sec=config.limit("shell_timeout_sec"),
            shell_timeout_max_sec=config.limit("shell_timeout_max_sec"),
            plan_calls_per_turn=config.limit("plan_calls_per_turn"),
        )


class Actions(Protocol):
    """도구가 kernel 상태(계획, 장부)를 바꾸는 유일한 통로. 구현은 kernel이 가진다."""

    @property
    def tool_uses_this_turn(self) -> int: ...

    @property
    def plan_calls_this_turn(self) -> int: ...

    def set_plan(self, goal: str, steps: list[str], completed: int) -> None: ...

    def ledger_record(self, kind: str, text: str, quote: str | None) -> str: ...


@dataclass
class ToolEnv:
    workspace: Workspace
    limits: ToolLimits = field(default_factory=ToolLimits)
    read_cache: ReadCache = field(default_factory=ReadCache)
    artifacts: ArtifactLog = field(default_factory=ArtifactLog)
    actions: Actions | None = None
    session_id: str = ""


class Tool(Protocol):
    name: str
    parameters: dict[str, Any]

    def description(self) -> str: ...

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult: ...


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
    if kind == "array":  # 1단계 도구는 문자열 배열만 쓴다
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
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


class ToolRegistry:
    def __init__(self, tools: list[Tool]) -> None:
        self._tools = {t.name: t for t in tools}

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def definitions(self) -> list[dict[str, Any]]:
        return [definition(t) for t in self._tools.values()]

    def execute(self, name: str, raw_arguments: str, env: ToolEnv) -> ToolResult:
        """도구 하나를 실행한다. 오류는 예외로 새지 않고 ToolResult(ok=False)로 돌려준다.

        긴 결과는 대화에 넣기 전에 여기서 앞부분만 남긴다. 오류와 실패한 명령은 자르지 않는다.
        """
        tool = self._tools.get(name)
        try:
            if tool is None:
                raise ToolError(
                    f"알 수 없는 도구: {name}",
                    f"사용할 수 있는 도구: {', '.join(self._tools)}",
                    "목록에 있는 도구만 호출하세요.",
                )
            try:
                args = json.loads(raw_arguments or "{}")
            except ValueError as exc:
                raise ToolError(
                    f"{name}의 인자가 올바른 JSON이 아님",
                    str(exc)[:120],
                    "JSON 객체로 다시 호출하세요.",
                ) from exc
            validate_args(name, tool.parameters, args)
            result = tool.run(args, env)
        except ToolError as exc:
            return ToolResult(ok=False, text=exc.format(), keep_full=True)
        if result.ok and not result.keep_full and not result.truncated:
            cut = truncate_text(
                result.text,
                max_chars=env.limits.output_max_chars,
                max_lines=env.limits.output_max_lines,
            )
            if cut.truncated:
                return ToolResult(True, cut.text, truncated=True, meta=result.meta)
        return result
