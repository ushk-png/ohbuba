"""맥락 조립. 고정 앞부분 + 대화 + 꼬리를 모델에 보낼 메시지 목록으로 만드는 순수 함수."""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from typing import Any


@dataclass(frozen=True)
class Plan:
    goal: str
    steps: tuple[str, ...]
    completed: int = 0

    @property
    def remaining(self) -> tuple[str, ...]:
        return self.steps[self.completed:]


@dataclass(frozen=True)
class TailState:
    """꼬리에 들어갈 내용. 호출마다 맨 끝에만 붙이고 대화에는 저장하지 않는다."""

    profile: str = "coder"
    instructions: tuple[str, ...] = ()
    decisions: tuple[str, ...] = ()  # 오래된 것부터
    plan: Plan | None = None
    step_by_step: bool = False  # 단계 순서 강제: 지금 할 단계 하나를 따로 알린다
    artifacts: tuple[str, ...] = ()  # "경로(수정)" 형식, 오래된 것부터
    max_tokens: int = 300
    workbench: str = ""  # 지금 작업의 요약(작업대 Rev 2.39). 자체 상한 300토큰이라 꼬리 예산과 따로 붙인다


@dataclass(frozen=True)
class Assembled:
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    tail_dropped: int = 0  # 예산 때문에 꼬리에서 뺀 항목 수(상태 줄에는 남아 있다)


def system_prompt_template() -> str:
    return resources.files("ohbuba").joinpath("prompts", "system.md").read_text(encoding="utf-8")


def profile_documents() -> str:
    """코더·일반 지침. 둘 다 고정 앞부분에 넣고, 현재 프로필은 꼬리로만 알린다."""
    root = resources.files("ohbuba").joinpath("profiles")
    parts = [root.joinpath(name).read_text(encoding="utf-8").strip() for name in ("coder.md", "general.md")]
    return "\n\n".join(parts)


def estimate_tokens(text: str) -> int:
    """보고값이 없을 때만 쓰는 보수적 추정. 영문은 4글자당 1토큰, 한글 등은 글자당 1토큰으로 센다."""
    ascii_chars = sum(1 for c in text if ord(c) < 128)
    return math.ceil(ascii_chars / 4) + (len(text) - ascii_chars)


def estimate_messages_tokens(messages: Sequence[dict[str, Any]]) -> int:
    return estimate_tokens(json.dumps(list(messages), ensure_ascii=False))


def _tail_lines(tail: TailState, decisions: Sequence[str], artifacts: Sequence[str],
                steps: Sequence[str]) -> list[str]:
    lines = [f"현재 프로필: {tail.profile}"]
    if tail.instructions:
        lines.append("유효한 지시: " + " / ".join(tail.instructions))
    if decisions:
        lines.append("결정: " + " / ".join(decisions))
    if tail.plan is not None:
        lines.append(f"계획 목표: {tail.plan.goal}")
        if steps:
            lines.append("남은 단계: " + " → ".join(steps))
            if tail.step_by_step:
                lines.append(f"지금 할 단계: {steps[0]} (끝내면 plan_set으로 이 단계 하나만 완료 표시)")
    if artifacts:
        lines.append("최근 산출물: " + ", ".join(artifacts))
    return lines


TAIL_HEADER = "[시스템 상태, 사용자 요청 아님]"  # 꼬리 문장의 첫 줄(사용자 역할이지만 코드가 붙인 글)


def build_tail_text(tail: TailState) -> tuple[str, int]:
    """꼬리 문장과 예산 때문에 뺀 항목 수. 넘치면 오래된 결정부터 빼고, 그다음 오래된 산출물과 먼 단계."""
    decisions = list(tail.decisions)
    artifacts = list(tail.artifacts)
    steps = list(tail.plan.remaining) if tail.plan else []
    dropped = 0

    def text() -> str:
        return TAIL_HEADER + "\n" + "\n".join(_tail_lines(tail, decisions, artifacts, steps))

    while estimate_tokens(text()) > tail.max_tokens:
        if decisions:
            decisions.pop(0)  # 가장 오래된 결정
        elif artifacts:
            artifacts.pop(0)
        elif len(steps) > 1:
            steps.pop()  # 가장 먼 단계
        else:
            break  # 지시와 현재 프로필은 빼지 않는다
        dropped += 1
    return text(), dropped


def tail_message(tail: TailState | str) -> dict[str, Any]:
    if isinstance(tail, str):
        tail = TailState(profile=tail)
    content, _ = build_tail_text(tail)
    return {"role": "user", "content": content}


def assemble(
    *,
    system_prompt: str,
    tools: Sequence[dict[str, Any]],
    conversation: Sequence[dict[str, Any]],
    tail: TailState,
) -> Assembled:
    """입력을 바꾸지 않고 새 목록을 돌려준다(복사본이므로 호출자가 고쳐도 대화가 안 바뀐다)."""
    content, dropped = build_tail_text(tail)
    if tail.workbench:
        content = f"{content}\n\n{tail.workbench}"
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    messages.extend(copy.deepcopy(list(conversation)))
    messages.append({"role": "user", "content": content})
    return Assembled(messages=messages, tools=copy.deepcopy(list(tools)), tail_dropped=dropped)


__all__ = ["TAIL_HEADER", "Assembled", "Plan", "TailState", "assemble", "build_tail_text", "estimate_messages_tokens",
           "estimate_tokens", "profile_documents", "system_prompt_template", "tail_message"]
