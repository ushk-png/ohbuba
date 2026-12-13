"""models 인터페이스. 제공자 구현과 시험용 가짜가 같은 인터페이스를 쓴다."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from ohbuba.errors import ModelError

__all__ = ["Model", "ModelError", "ModelRequest", "ModelResponse", "ToolCall", "Usage"]


@dataclass(frozen=True)
class ModelRequest:
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    conv_id: str
    model: str
    purpose: str = "chat"
    timeout_sec: float | None = None


@dataclass(frozen=True)
class Usage:
    """제공자가 보고한 값. 보고하지 않은 항목은 None."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON 원문


@dataclass(frozen=True)
class ModelResponse:
    text: str | None
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = Usage()
    finish_reason: str | None = None
    # 제공자가 돌려준 불투명한 추론 상태. 다음 호출에 그대로 되돌려 보낸다(store=False 때문).
    reasoning_items: tuple[dict[str, Any], ...] = ()


class Model(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse: ...
