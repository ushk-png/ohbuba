"""도구 인터페이스와 인자 검사."""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from typing import Any, Protocol

from ohbuba.errors import ToolError
from ohbuba.tools.workspace import Workspace


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    text: str


@dataclass(frozen=True)
class ToolEnv:
    workspace: Workspace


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


_TYPES: dict[str, tuple[type, ...]] = {"string": (str,), "integer": (int,)}


def validate_args(tool_name: str, schema: dict[str, Any], args: Any) -> dict[str, Any]:
    """실행 전에 인자를 검사한다. 무엇이 틀렸는지 담아 ToolError로 돌려준다."""
    if not isinstance(args, dict):
        raise ToolError(
            f"{tool_name}의 인자가 객체가 아님",
            f"{type(args).__name__} 형식으로 왔습니다.",
            "인자를 JSON 객체({\"이름\": 값})로 다시 보내세요.",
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
        expected = _TYPES[spec["type"]]
        if not isinstance(value, expected) or (spec["type"] == "integer" and isinstance(value, bool)):
            raise ToolError(
                f"{tool_name}의 `{key}` 형식이 틀림",
                f"{spec['type']}이어야 하는데 {type(value).__name__} 값({value!r})이 왔습니다.",
                f"`{key}`를 {spec['type']}로 고쳐 다시 호출하세요.",
            )
        if spec["type"] == "integer" and "minimum" in spec and value < spec["minimum"]:
            raise ToolError(
                f"{tool_name}의 `{key}` 값이 범위 밖",
                f"{spec['minimum']} 이상이어야 하는데 {value}입니다.",
                f"`{key}`를 {spec['minimum']} 이상으로 고쳐 다시 호출하세요.",
            )
    return args


class ToolRegistry:
    def __init__(self, tools: list[Tool]) -> None:
        self._tools = {t.name: t for t in tools}

    def definitions(self) -> list[dict[str, Any]]:
        return [definition(t) for t in self._tools.values()]

    def execute(self, name: str, raw_arguments: str, env: ToolEnv) -> ToolResult:
        """도구 하나를 실행한다. 오류는 예외로 새지 않고 ToolResult(ok=False)로 돌려준다."""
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
            return tool.run(args, env)
        except ToolError as exc:
            return ToolResult(ok=False, text=exc.format())
