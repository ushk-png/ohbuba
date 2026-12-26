"""models 인터페이스. 제공자 구현과 시험용 가짜가 같은 인터페이스를 쓴다."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from ohbuba.errors import ModelError

__all__ = ["Model", "ModelError", "ModelRequest", "ModelResponse", "SearchCall", "ToolCall", "Usage"]


@dataclass(frozen=True)
class ModelRequest:
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    conv_id: str
    model: str
    purpose: str = "chat"
    timeout_sec: float | None = None
    web_search: bool = False  # 공급자 내장 웹 검색을 쓰게 한다(설정 tools.web.search_enabled)
    reasoning_effort: str = ""  # 사용자가 고른 추론 강도(공급자 값). 비어 있으면 보내지 않는다


@dataclass(frozen=True)
class Usage:
    """제공자가 보고한 값. 보고하지 않은 항목은 None."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    search_calls: int | None = None  # 공급자가 보고한 내장 검색 호출 횟수
    reasoning_tokens: int | None = None  # 추론 토큰(출력 토큰에 포함된 몫). 공급자가 안 주면 None


@dataclass(frozen=True)
class SearchCall:
    """공급자 서버가 실행한 검색 한 번. 코드는 실행 뒤에야 본다(실행 전에 막을 수 없다)."""

    kind: str  # search / find_in_page / open_page 등 공급자가 쓴 동작 이름
    query: str | None = None
    url: str | None = None
    pattern: str | None = None
    sources: tuple[str, ...] = ()  # 결과 주소 목록(제목과 발췌는 오지 않는다)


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
    searches: tuple[SearchCall, ...] = ()


class Model(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse: ...
