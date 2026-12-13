from __future__ import annotations

import copy

from ohbuba.context import TailState, assemble, tail_message
from ohbuba.kernel.session import build_system_prompt

CONV = [
    {"role": "user", "content": "a.py 읽어"},
    {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "type": "function",
                                                       "function": {"name": "files_read", "arguments": "{}"}}]},
    {"role": "tool", "tool_call_id": "1", "content": "내용"},
]
TOOLS = [{"type": "function", "function": {"name": "files_read", "description": "d", "parameters": {}}}]


def _assemble(profile="coder", conv=CONV):
    return assemble(system_prompt="SYS", tools=TOOLS, conversation=conv, tail=TailState(profile=profile))


def test_layout_is_prefix_conversation_tail():
    out = _assemble()
    assert out.messages[0] == {"role": "system", "content": "SYS"}
    assert out.messages[1:-1] == CONV
    assert out.messages[-1] == tail_message(TailState(profile="coder"))
    assert out.tools == TOOLS


def test_empty_tail_is_header_plus_one_profile_line():
    """장부, 계획, 산출물이 없으면 꼬리는 현재 프로필 한 줄뿐이다."""
    lines = tail_message("general")["content"].split("\n")
    assert len(lines) == 2 and lines[0].startswith("[시스템 상태") and "general" in lines[1]


def test_assemble_does_not_mutate_inputs_and_returns_copies():
    conv = copy.deepcopy(CONV)
    out = _assemble(conv=conv)
    out.messages[1]["content"] = "변조"
    out.messages[2]["tool_calls"][0]["id"] = "변조"
    out.tools[0]["function"]["name"] = "변조"
    assert conv == CONV and TOOLS[0]["function"]["name"] == "files_read"


def test_assemble_is_deterministic():
    assert _assemble() == _assemble()


def test_profile_change_changes_only_the_tail():
    a, b = _assemble("coder"), _assemble("general")
    assert a.messages[:-1] == b.messages[:-1] and a.tools == b.tools
    assert a.messages[-1] != b.messages[-1]


def test_tail_copies_do_not_pile_up_when_conversation_grows():
    out1 = _assemble()
    out2 = _assemble(conv=CONV + [{"role": "assistant", "content": "끝"}])
    for out in (out1, out2):
        assert sum("[시스템 상태" in m["content"] for m in out.messages) == 1


def test_system_prompt_is_stable_and_has_no_volatile_values():
    first, second = build_system_prompt(), build_system_prompt()
    assert first == second
    assert "{" not in first  # 자리표시자가 남지 않음
    assert "단계별로 생각" not in first  # 추론은 모델에 맡김
