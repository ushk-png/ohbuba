"""비교 작업 프로세스와 부모 사이의 모델 호출 전달(JSON 한 줄씩). 로그인 토큰은 작업 프로세스로 가지 않는다."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from ohbuba.models.base import ModelRequest, ModelResponse, SearchCall, ToolCall, Usage


def request_from(data: dict[str, Any]) -> ModelRequest:
    return ModelRequest(**data)


def response_from(data: dict[str, Any]) -> ModelResponse:
    return ModelResponse(
        text=data["text"], tool_calls=tuple(ToolCall(**c) for c in data["tool_calls"]), usage=Usage(**data["usage"]),
        finish_reason=data["finish_reason"], reasoning_items=tuple(data["reasoning_items"]),
        searches=tuple(SearchCall(**{**c, "sources": tuple(c["sources"])}) for c in data["searches"]))


def to_dict(value: ModelRequest | ModelResponse) -> dict[str, Any]:
    return asdict(value)
