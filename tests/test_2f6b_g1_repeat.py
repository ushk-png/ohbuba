"""2F-6b G1: 같은 문장(12자 이상)이 바로 이어 3번 나오면 첫 사본만 남긴다. 그 밖의 반복은 그대로다."""

from __future__ import annotations

import json

import httpx
import pytest

from ohbuba.models.base import ModelRequest
from ohbuba.models.xai import XaiModel

NOTE = "(같은 문장이 반복되어 출력을 멈췄습니다)"
S = "작업 결과를 다시 확인하겠습니다."


def _model(text, *, calls=(), purpose="chat"):
    output = [{"type": "message", "content": [{"type": "output_text", "text": text}]}]
    output += [{"type": "function_call", "call_id": f"c{i}", "name": "files_read", "arguments": a}
               for i, a in enumerate(calls)]
    events = [{"type": "response.completed", "response": {"status": "completed", "output": output,
                                                          "usage": {"input_tokens": 100, "output_tokens": 50}}}]
    body = "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events)
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    model = XaiModel(lambda force: "fake", client=httpx.Client(transport=httpx.MockTransport(handler)))
    got = model.complete(ModelRequest(messages=[{"role": "user", "content": "x"}], tools=[], conv_id="c",
                                      model="m", purpose=purpose))
    assert len(sent) == 1  # 재시도 없음
    return got


@pytest.mark.parametrize("text", [
    f"시작합니다.\n{S}\n{S}\n{S}\n{S}\n뒤의 글",
    f"시작합니다. {S} {S} {S} 뒤의 글",
    f"시작합니다.\n\n{S}\n\n{S}\n\n{S}",
    f"시작합니다. {S}{S}{S}",
])
def test_three_in_a_row_keeps_only_the_first_copy(text):
    got = _model(text)
    assert got.text.count(S) == 1 and got.text.startswith("시작합니다.") and got.text.endswith(NOTE)
    assert "뒤의 글" not in got.text
    assert got.finish_reason == "stop" and (got.usage.input_tokens, got.usage.output_tokens) == (100, 50)


@pytest.mark.parametrize("text", [
    f"{S}\n다른 문장을 여기에 둡니다.\n{S}\n다른 문장을 여기에 둡니다.\n{S}",
    f"{S}\n{S}",
    "```\n" + f"{S}\n" * 4 + "```\n끝",
    f"    {S}\n    {S}\n    {S}",
    "네 맞아요.\n" * 5,
    "| 항목 이름이 같은 표의 한 줄 | 값 |\n" * 4,
    "- 확인이 필요한 항목이 더 있습니다\n" * 4,
    f"{S}\n{S}\n```\ncode\n```\n{S}",
    "버전 1.2.3.4.5.6.7.8.9 설명은 file.tar.gz.backup.old 입니다.",
])
def test_normal_output_is_untouched(text):
    assert _model(text).text == text


def test_tool_calls_and_their_arguments_are_not_touched():
    args = json.dumps({"path": f"{S}{S}{S}{S}"}, ensure_ascii=False)
    got = _model(f"{S} {S} {S}", calls=[args, args, args])
    assert [c.arguments for c in got.tool_calls] == [args] * 3 and got.finish_reason == "tool_calls"
    assert got.text.count(S) == 1


def test_machine_read_purposes_are_left_alone():
    text = f"{S}\n{S}\n{S}"
    assert _model(text, purpose="limit_review").text == text
