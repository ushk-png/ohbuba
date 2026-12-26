"""시험용 가짜 모델. 미리 정한 응답을 차례로 돌려주고 받은 요청을 기록한다."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterable
from typing import Any

from ohbuba.models.base import ModelRequest, ModelResponse, SearchCall, ToolCall, Usage

Step = ModelResponse | Callable[[ModelRequest], ModelResponse]


def text_response(text: str, *, input_tokens: int = 100, output_tokens: int = 10,
                  cached_tokens: int | None = 0, searches: tuple[SearchCall, ...] = (),
                  search_calls: int | None = None, reasoning_tokens: int | None = None) -> ModelResponse:
    usage = Usage(input_tokens, output_tokens, cached_tokens, search_calls, reasoning_tokens)
    return ModelResponse(text=text, usage=usage, finish_reason="stop", searches=searches)


def tool_response(*calls: tuple[str, dict[str, Any] | str], input_tokens: int = 100,
                  output_tokens: int = 10, cached_tokens: int | None = 0,
                  searches: tuple[SearchCall, ...] = (), search_calls: int | None = None, reasoning_tokens: int | None = None) -> ModelResponse:
    """tool_response(("files_read", {"path": "a.txt"}), ...). 인자가 str이면 JSON 원문으로 쓴다."""
    tool_calls = tuple(
        ToolCall(id=f"call_{i}", name=name,
                 arguments=args if isinstance(args, str) else json.dumps(args))
        for i, (name, args) in enumerate(calls)
    )
    usage = Usage(input_tokens, output_tokens, cached_tokens, search_calls, reasoning_tokens)
    return ModelResponse(text=None, tool_calls=tool_calls, usage=usage, finish_reason="tool_calls",
                         searches=searches)


class FakeModel:
    def __init__(self, steps: Iterable[Step]) -> None:
        self._steps = list(steps)
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        # 호출 시점의 모습을 보존한다(이후 대화가 늘어나도 바뀌지 않게 복사).
        self.requests.append(
            ModelRequest(
                messages=copy.deepcopy(request.messages),
                tools=copy.deepcopy(request.tools),
                conv_id=request.conv_id,
                model=request.model,
                purpose=request.purpose,
                timeout_sec=request.timeout_sec,
                web_search=request.web_search,
                reasoning_effort=request.reasoning_effort,
            )
        )
        if not self._steps:
            raise AssertionError("가짜 모델의 준비된 응답이 모두 소진됨")
        step = self._steps.pop(0)
        return step(request) if callable(step) else step
