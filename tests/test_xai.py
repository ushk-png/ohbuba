from __future__ import annotations

import json

import httpx
import pytest

from ohbuba.errors import ModelError
from ohbuba.models.base import ModelRequest
from ohbuba.models.xai import (
    XaiModel,
    iter_sse,
    to_responses_input,
    to_responses_tools,
)

TOOLS = [{"type": "function", "function": {"name": "files_read", "description": "d",
                                           "parameters": {"type": "object", "properties": {}}}}]


def sse(*events: dict) -> bytes:
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events) + b"data: [DONE]\n\n"


def completed(output, usage=None):
    return {"type": "response.completed", "response": {"status": "completed", "output": output,
                                                       "usage": usage or {}}}


def text_item(text):
    return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}


def make_model(handler, tokens=None):
    seen = []

    def provider(force):
        seen.append(force)
        return "tok-new" if force else "tok"

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return XaiModel(tokens or provider, client=client), seen


def req(**over):
    base = dict(messages=[{"role": "system", "content": "SYS"}, {"role": "user", "content": "안녕"}],
                tools=TOOLS, conv_id="sess-1", model="grok-4.7")
    base.update(over)
    return ModelRequest(**base)


def test_request_wire_format_and_headers():
    captured = {}

    def handler(request):
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        captured["url"] = str(request.url)
        return httpx.Response(200, content=sse(completed([text_item("반가워요")])))

    model, _ = make_model(handler)
    model.complete(req())
    h, body = captured["headers"], captured["body"]
    assert captured["url"].endswith("/v1/responses")
    assert h["authorization"] == "Bearer tok"
    assert h["x-grok-conv-id"] == "sess-1" and h["x-grok-session-id"] == "sess-1"
    assert h["x-grok-client-identifier"] == "ohbuba"
    assert body["stream"] is True and body["store"] is False
    assert body["instructions"] == "SYS"
    assert body["input"] == [{"role": "user", "content": [{"type": "input_text", "text": "안녕"}]}]
    assert body["tools"] == [{"type": "function", "name": "files_read", "description": "d",
                              "parameters": {"type": "object", "properties": {}}}]
    assert body["parallel_tool_calls"] is True
    assert "reasoning.encrypted_content" in body["include"]


def test_conv_id_header_is_constant_across_calls_and_req_id_differs():
    ids, reqs = [], []

    def handler(request):
        ids.append(request.headers["x-grok-conv-id"])
        reqs.append(request.headers["x-grok-req-id"])
        return httpx.Response(200, content=sse(completed([text_item("a")])))

    model, _ = make_model(handler)
    for _ in range(3):
        model.complete(req())
    assert set(ids) == {"sess-1"} and len(set(reqs)) == 3


def test_text_and_usage_parsed_including_cached_tokens():
    usage = {"input_tokens": 1200, "output_tokens": 30,
             "input_tokens_details": {"cached_tokens": 1000}}

    def handler(_r):
        return httpx.Response(200, content=sse(completed([text_item("답")], usage)))

    model, _ = make_model(handler)
    resp = model.complete(req())
    assert resp.text == "답" and resp.tool_calls == () and resp.finish_reason == "stop"
    assert (resp.usage.input_tokens, resp.usage.output_tokens, resp.usage.cached_tokens) == (1200, 30, 1000)


def test_missing_usage_fields_stay_none_not_estimated():
    model, _ = make_model(lambda _r: httpx.Response(200, content=sse(completed([text_item("a")]))))
    usage = model.complete(req()).usage
    assert (usage.input_tokens, usage.output_tokens, usage.cached_tokens) == (None, None, None)


def test_parallel_tool_calls_and_reasoning_items_parsed():
    out = [
        {"type": "reasoning", "id": "r1", "encrypted_content": "opaque"},
        {"type": "function_call", "call_id": "c1", "name": "files_read", "arguments": '{"path": "a"}'},
        {"type": "function_call", "call_id": "c2", "name": "files_read", "arguments": '{"path": "b"}'},
    ]
    model, _ = make_model(lambda _r: httpx.Response(200, content=sse(completed(out))))
    resp = model.complete(req())
    assert [c.id for c in resp.tool_calls] == ["c1", "c2"]
    assert resp.tool_calls[0].arguments == '{"path": "a"}'
    assert resp.finish_reason == "tool_calls"
    assert resp.reasoning_items[0]["encrypted_content"] == "opaque"


def test_output_assembled_from_item_done_events_when_completed_is_empty():
    events = [
        {"type": "response.output_item.done", "output_index": 0, "item": text_item("조각")},
        completed([]),
    ]
    model, _ = make_model(lambda _r: httpx.Response(200, content=sse(*events)))
    assert model.complete(req()).text == "조각"


def test_401_refreshes_token_once_then_retries():
    calls = []

    def handler(request):
        calls.append(request.headers["authorization"])
        if len(calls) == 1:
            return httpx.Response(401, text="expired")
        return httpx.Response(200, content=sse(completed([text_item("ok")])))

    model, forces = make_model(handler)
    assert model.complete(req()).text == "ok"
    assert calls == ["Bearer tok", "Bearer tok-new"] and forces == [False, True]


def test_persistent_401_gives_login_hint():
    model, _ = make_model(lambda _r: httpx.Response(401, text="no"))
    with pytest.raises(ModelError) as info:
        model.complete(req())
    assert "ohbuba login" in info.value.format()


@pytest.mark.parametrize("status", [400, 404, 500])
def test_http_errors_carry_what_why_next(status):
    model, _ = make_model(lambda _r: httpx.Response(status, text="나쁜 요청 본문"))
    with pytest.raises(ModelError) as info:
        model.complete(req())
    msg = info.value.format()
    assert f"HTTP {status}" in msg and "이유:" in msg and "다음:" in msg


def test_stream_closed_before_completed_is_an_error():
    model, _ = make_model(lambda _r: httpx.Response(200, content=b"data: {\"type\": \"response.created\"}\n\n"))
    with pytest.raises(ModelError):
        model.complete(req())


def test_failed_event_is_an_error():
    ev = {"type": "response.failed", "response": {"error": {"message": "내부 오류"}}}
    model, _ = make_model(lambda _r: httpx.Response(200, content=sse(ev)))
    with pytest.raises(ModelError) as info:
        model.complete(req())
    assert "내부 오류" in info.value.format()


def test_timeout_becomes_model_error():
    def handler(_r):
        raise httpx.ReadTimeout("slow")

    model, _ = make_model(handler)
    with pytest.raises(ModelError) as info:
        model.complete(req(timeout_sec=5))
    assert "시간 안에" in info.value.format()


def test_conversion_of_tool_round_trip_and_reasoning_replay():
    messages = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "읽어"},
        {"role": "assistant", "content": "", "x_reasoning": [{"type": "reasoning", "id": "r1",
                                                              "encrypted_content": "o"}],
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "files_read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "1\tx"},
        {"role": "assistant", "content": "끝"},
        {"role": "user", "content": "[시스템 상태, 사용자 요청 아님] 현재 프로필: coder"},
    ]
    instructions, items = to_responses_input(messages)
    assert instructions == "SYS"
    assert [i.get("type") or i["role"] for i in items] == [
        "user", "reasoning", "function_call", "function_call_output", "message", "user"]
    assert items[2] == {"type": "function_call", "call_id": "c1", "name": "files_read", "arguments": "{}"}
    assert items[3] == {"type": "function_call_output", "call_id": "c1", "output": "1\tx"}


def test_tool_conversion_is_flat():
    assert to_responses_tools(TOOLS)[0]["name"] == "files_read"


def test_iter_sse_ignores_done_and_garbage():
    lines = ["event: x", 'data: {"a": 1}', "", "data: [DONE]", "", "data: not json", "", 'data: {"b": 2}']
    assert list(iter_sse(iter(lines))) == [{"a": 1}, {"b": 2}]


def test_from_oauth_without_login_says_how_to_log_in():
    with pytest.raises(ModelError) as info:
        XaiModel.from_oauth()
    msg = info.value.format()
    assert "ohbuba login" in msg and "API 키" not in msg
