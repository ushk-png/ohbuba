"""맥락 조립. 고정 앞부분 + 대화 + 꼬리를 모델에 보낼 메시지 목록으로 만드는 순수 함수."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from typing import Any


@dataclass(frozen=True)
class Assembled:
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]


def system_prompt_template() -> str:
    return resources.files("ohbuba").joinpath("prompts", "system.md").read_text(encoding="utf-8")


def tail_message(profile: str) -> dict[str, Any]:
    """꼬리: 호출마다 맨 끝에만 붙이고 대화에는 저장하지 않는다."""
    return {"role": "user", "content": f"[시스템 상태, 사용자 요청 아님] 현재 프로필: {profile}"}


def assemble(
    *,
    system_prompt: str,
    tools: Sequence[dict[str, Any]],
    conversation: Sequence[dict[str, Any]],
    profile: str,
) -> Assembled:
    """입력을 바꾸지 않고 새 목록을 돌려준다(복사본이므로 호출자가 고쳐도 대화가 안 바뀐다)."""
    messages = [{"role": "system", "content": system_prompt}]
    messages.extend(copy.deepcopy(list(conversation)))
    messages.append(tail_message(profile))
    return Assembled(messages=messages, tools=copy.deepcopy(list(tools)))
