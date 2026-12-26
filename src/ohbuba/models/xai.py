"""xAI(Grok) 구현. 구독 OAuth 토큰으로 Responses API(SSE)를 호출한다.

API 키는 쓰지 않는다. 토큰은 ohbuba.auth가 관리하고, 이 모듈은 토큰을 돌려주는 함수만 받는다.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx

from ohbuba import auth
from ohbuba.models.base import ModelError, ModelRequest, ModelResponse, SearchCall, ToolCall, Usage
from ohbuba.models.recovery import (
    AUTH,
    SERVER,
    TIMEOUT,
    ProviderError,
    classify_http,
    parse_retry_after,
)
from ohbuba.models.repeat import cut_repeats

RESPONSES_URL = "https://cli-chat-proxy.grok.com/v1/responses"
MODELS_URL = "https://cli-chat-proxy.grok.com/v1/models"
CONV_ID_HEADER = "x-grok-conv-id"

TokenProvider = Callable[[bool], str]  # (force_refresh) -> access token


def build_headers(token: str, *, conv_id: str, model: str, agent_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "X-XAI-Token-Auth": "xai-grok-cli",
        "x-authenticateresponse": "authenticate-response",
        "x-grok-client-version": auth.CLIENT_VERSION,
        "x-grok-client-identifier": "ohbuba",
        "x-grok-client-mode": "headless",
        CONV_ID_HEADER: conv_id,  # 세션마다 하나로 고정한다(캐시 키)
        "x-grok-session-id": conv_id,
        "x-grok-req-id": str(uuid.uuid4()),
        "x-grok-model-override": model,
        "x-grok-agent-id": agent_id,
        "User-Agent": auth.user_agent(),
        "accept": "text/event-stream",
        "content-type": "application/json",
    }


_MEDIA = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}


def _image_part(path: str) -> dict[str, Any]:
    """저장된 첨부 이미지(메타데이터를 뺀 것)를 Responses API의 input_image로 바꾼다."""
    p = Path(path)
    media = _MEDIA.get(p.suffix.lstrip(".").lower(), "image/png")
    try:
        data = base64.b64encode(p.read_bytes()).decode("ascii")
    except OSError:
        return {"type": "input_text", "text": f"[이미지를 읽지 못함: {p.name}]"}
    return {"type": "input_image", "image_url": f"data:{media};base64,{data}"}


def to_responses_input(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """대화(채팅 형식)를 Responses API의 (instructions, input 항목들)로 바꾼다."""
    instructions: list[str] = []
    items: list[dict[str, Any]] = []
    for message in messages:
        role = message["role"]
        if role == "system":
            instructions.append(str(message["content"]))
        elif role == "user":
            parts: list[dict[str, Any]] = [{"type": "input_text", "text": message["content"]}]
            for path in message.get("x_images") or []:
                parts.append(_image_part(path))
            items.append({"role": "user", "content": parts})
        elif role == "assistant":
            items.extend(message.get("x_reasoning") or [])
            if message.get("content"):
                items.append(
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": message["content"]}],
                    }
                )
            for call in message.get("tool_calls") or []:
                items.append(
                    {
                        "type": "function_call",
                        "call_id": call["id"],
                        "name": call["function"]["name"],
                        "arguments": call["function"]["arguments"],
                    }
                )
        elif role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": message["tool_call_id"],
                    "output": message["content"],
                }
            )
        else:
            raise ValueError(f"알 수 없는 메시지 역할: {role!r}")
    return "\n\n".join(instructions), items


def to_responses_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for tool in tools:
        fn = tool["function"]
        out.append(
            {
                "type": "function",
                "name": fn["name"],
                "description": fn.get("description", ""),
                "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
            }
        )
    return out


def parse_usage(usage: dict[str, Any] | None) -> Usage:
    """제공자가 보고한 값만 읽는다. 보고되지 않은 항목은 None(추정하지 않음)."""
    usage = usage or {}
    details = usage.get("input_tokens_details") or {}
    server_tools = usage.get("server_side_tool_usage_details") or {}
    searches = server_tools.get("web_search_calls")
    reasoning = (usage.get("output_tokens_details") or {}).get("reasoning_tokens")
    return Usage(
        input_tokens=usage.get("input_tokens"),
        output_tokens=usage.get("output_tokens"),
        cached_tokens=details.get("cached_tokens"),
        search_calls=searches if isinstance(searches, int) and not isinstance(searches, bool) else None,
        reasoning_tokens=reasoning if isinstance(reasoning, int) and not isinstance(reasoning, bool) else None,
    )


def parse_search_call(item: dict[str, Any]) -> SearchCall:
    """`web_search_call` 항목에서 검색어, 주소, 결과 주소 목록만 꺼낸다."""
    action = item.get("action") or {}
    sources = tuple(
        str(s["url"]) for s in (action.get("sources") or []) if isinstance(s, dict) and s.get("url")
    )
    return SearchCall(
        kind=str(action.get("type") or "unknown"),
        query=action.get("query") if isinstance(action.get("query"), str) else None,
        url=action.get("url") if isinstance(action.get("url"), str) else None,
        pattern=action.get("pattern") if isinstance(action.get("pattern"), str) else None,
        sources=sources,
    )


def iter_sse(lines: Iterator[str]) -> Iterator[dict[str, Any]]:
    """SSE 줄에서 JSON 이벤트를 차례로 꺼낸다."""
    data: list[str] = []
    for line in lines:
        if line == "":
            if data:
                raw = "\n".join(data)
                data = []
                if raw.strip() != "[DONE]":
                    try:
                        yield json.loads(raw)
                    except ValueError:
                        continue
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        raw = "\n".join(data)
        if raw.strip() != "[DONE]":
            try:
                yield json.loads(raw)
            except ValueError:
                pass


def parse_events(events: Iterator[dict[str, Any]], *, deadline: float | None = None) -> ModelResponse:
    done_items: dict[int, dict[str, Any]] = {}
    completed: dict[str, Any] | None = None
    for event in events:
        if deadline is not None and time.monotonic() > deadline:
            raise _timeout_error()
        kind = event.get("type")
        if kind == "response.output_item.done" and isinstance(event.get("item"), dict):
            done_items[int(event.get("output_index", len(done_items)))] = event["item"]
        elif kind in ("response.completed", "response.incomplete"):
            completed = event.get("response") or {}
            break
        elif kind in ("error", "response.failed"):
            detail = event.get("error") or (event.get("response") or {}).get("error") or event
            if "server_error" in str(detail).lower() or "overloaded" in str(detail).lower():
                raise ProviderError("모델 서버 오류(스트림 중)", str(detail)[:300], "같은 요청을 다시 보냅니다.",
                                    kind=SERVER)
            raise ModelError(
                "모델 응답이 실패로 끝남",
                str(detail)[:300],
                "같은 요청을 그대로 다시 보내도 소용없을 수 있습니다. 사용자에게 알리세요.",
            )
    if completed is None:
        raise ProviderError(
            "모델 응답이 끝나기 전에 스트림이 닫힘",
            "완료 이벤트(response.completed)를 받지 못했습니다. 받은 부분 응답은 버립니다.",
            "같은 요청을 다시 보냅니다.",
            kind=TIMEOUT,
        )
    output = completed.get("output") or [done_items[k] for k in sorted(done_items)]
    texts: list[str] = []
    calls: list[ToolCall] = []
    reasoning: list[dict[str, Any]] = []
    searches: list[SearchCall] = []
    for item in output:
        kind = item.get("type")
        if kind == "web_search_call":
            searches.append(parse_search_call(item))
        elif kind == "message":
            for part in item.get("content") or []:
                if part.get("type") == "output_text" and part.get("text"):
                    texts.append(part["text"])
        elif kind == "function_call":
            calls.append(
                ToolCall(
                    id=str(item.get("call_id") or item.get("id") or ""),
                    name=str(item["name"]),
                    arguments=str(item.get("arguments") or "{}"),
                )
            )
        elif kind == "reasoning" and item.get("encrypted_content"):
            reasoning.append(item)
    status = completed.get("status")
    if status == "incomplete":
        finish = "length"
    else:
        finish = "tool_calls" if calls else "stop"
    return ModelResponse(
        text="".join(texts) or None,
        tool_calls=tuple(calls),
        usage=parse_usage(completed.get("usage")),
        finish_reason=finish,
        reasoning_items=tuple(reasoning),
        searches=tuple(searches),
    )


def _timeout_error() -> ProviderError:
    return ProviderError(
        "모델 호출이 시간 안에 끝나지 않음",
        "응답이 제한 시간 안에 오지 않았습니다.",
        "사용자에게 알리고 잠시 뒤 다시 시도하게 하세요.",
        kind=TIMEOUT,
    )


ANSWER_PURPOSES = ("chat", "retry", "nudge", "review")  # 사람이 읽는 답. 코드가 읽는 JSON 답은 건드리지 않는다


class XaiModel:
    def __init__(
        self,
        token_provider: TokenProvider,
        *,
        url: str = RESPONSES_URL,
        client: httpx.Client | None = None,
    ) -> None:
        self._token_provider = token_provider
        self._url = url
        self._client = client or httpx.Client()
        self._agent_id = str(uuid.uuid4())

    @classmethod
    def from_oauth(cls, *, require_login: bool = True) -> XaiModel:
        """저장된 OAuth 로그인을 쓴다. 로그인이 없으면 안내와 함께 오류.

        require_login=False(웹 화면)면 지금 오류를 내지 않는다. 토큰은 부를 때마다 파일에서 읽으므로, 켠 뒤에 로그인해도
        다시 시작하지 않고 쓰이고, 그 전에 질문하면 로그인 안내 오류가 답으로 간다."""
        if require_login and auth.load_token() is None:
            raise ModelError(
                "xAI에 로그인되어 있지 않음",
                "저장된 OAuth 토큰이 없습니다.",
                f"`{auth.LOGIN_COMMAND}`을 실행해 로그인한 뒤 다시 시작하세요.",
            )
        return cls(lambda force: auth.get_access_token(force_refresh=force))

    def _body(self, request: ModelRequest) -> dict[str, Any]:
        instructions, items = to_responses_input(request.messages)
        body: dict[str, Any] = {
            "model": request.model,
            "store": False,
            "stream": True,
            "instructions": instructions,
            "input": items,
            "include": ["reasoning.encrypted_content"],
        }
        if request.reasoning_effort:
            body["reasoning"] = {"effort": request.reasoning_effort}
        tools = to_responses_tools(request.tools)
        if request.web_search:
            tools.append({"type": "web_search"})  # 공급자 서버가 실행하는 내장 검색
        if tools:
            body.update({"tools": tools, "tool_choice": "auto", "parallel_tool_calls": True})
        return body

    def complete(self, request: ModelRequest) -> ModelResponse:
        body = self._body(request)
        deadline = time.monotonic() + request.timeout_sec if request.timeout_sec else None
        try:
            for force in (False, True):
                token = self._token_provider(force)
                headers = build_headers(
                    token, conv_id=request.conv_id, model=request.model, agent_id=self._agent_id
                )
                read_timeout = min(request.timeout_sec or 300.0, 300.0)
                timeout = httpx.Timeout(connect=15.0, read=read_timeout, write=30.0, pool=15.0)
                with self._client.stream(
                    "POST", self._url, json=body, headers=headers, timeout=timeout
                ) as response:
                    if response.status_code == 401:
                        response.read()
                        if not force:
                            continue  # 토큰을 강제로 갱신해 한 번만 다시 시도
                        break
                    if response.status_code != 200:
                        response.read()
                        raise classify_http(response.status_code, response.text,
                                            parse_retry_after(response.headers.get("retry-after")))
                    answer = parse_events(iter_sse(response.iter_lines()), deadline=deadline)
                    if request.purpose in ANSWER_PURPOSES and answer.text:  # 사용량과 도구 호출은 그대로 둔다
                        answer = replace(answer, text=cut_repeats(answer.text))
                    return answer
        except auth.AuthError as exc:  # 토큰 갱신이 거절됨: 다시 로그인해야 한다
            raise ProviderError(exc.what, exc.why, exc.next_step, kind=AUTH) from exc
        except httpx.TimeoutException as exc:
            raise _timeout_error() from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                "모델 서버와 통신하지 못함",
                type(exc).__name__,
                "네트워크 상태를 확인한 뒤 다시 시도합니다.",
                kind=TIMEOUT,
            ) from exc
        raise classify_http(401, "")  # 두 번째 시도도 401
