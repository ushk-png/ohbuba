"""긴 과제용 흐름 실행기(evals/flow_sim/flow.py를 다시 씀). agent·agents·log, 상한, 모델 호출마다의 토큰 기록.

코드 추출·거절·실행은 flow_sim/flow.py의 것을 쓴다(extract_code는 줄 맨 앞의 닫는 울타리만 인정하게 고쳐 둠).
달라진 것: 시도 상한 환산 $5·90분, 에이전트 한 번 25분, 답 길이 12000자, 에이전트마다 호출별 토큰을 남긴다.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import flow as old  # evals/flow_sim/flow.py

extract_code, execute, rejected = old.extract_code, old.execute, old.rejected
SAFE_BUILTINS = old.SAFE_BUILTINS
LimitReached = old.LimitReached
MAX_AGENTS = 8
MAX_COST_USD = 5.0
MAX_SECONDS = 90 * 60
AGENT_MINUTES = 25
ANSWER_CHARS = 12000


@dataclass
class AgentRun:
    text: str
    cost: float
    seconds: float = 0.0
    calls: list[dict[str, Any]] = field(default_factory=list)  # 모델 호출마다 {purpose, input_tokens, output_tokens, cached_tokens, cost_usd}


@dataclass
class Flow:
    """run_agent(지시, 남은 비용, 남은 초) -> AgentRun. 상한은 여기 한 곳에서만 본다."""

    run_agent: Callable[[str, float, float], AgentRun]
    max_agents: int = MAX_AGENTS
    max_cost: float = MAX_COST_USD
    max_seconds: float = MAX_SECONDS
    clock: Callable[[], float] = time.monotonic
    calls: int = 0
    cost: float = 0.0
    logs: list[str] = field(default_factory=list)
    runs: list[AgentRun] = field(default_factory=list)
    stopped: str = ""

    def __post_init__(self) -> None:
        self.started = self.clock()

    def agent(self, prompt: str) -> str:
        left_cost = self.max_cost - self.cost
        left_time = self.max_seconds - (self.clock() - self.started)
        reason = ("에이전트 수" if self.calls >= self.max_agents else "비용" if left_cost <= 0 else "시간" if left_time < 60 else "")
        if reason:
            self.stopped = reason
            raise LimitReached(f"흐름 상한에 닿음: {reason}")
        self.calls += 1
        got = self.run_agent(str(prompt), left_cost, left_time)
        self.cost += got.cost
        self.runs.append(got)
        return got.text[:ANSWER_CHARS]

    def agents(self, prompts: list[str]) -> list[str]:
        return [self.agent(p) for p in prompts]

    def log(self, text: str) -> None:
        self.logs.append(str(text)[:1000])


WRITER_SYSTEM = f"""당신은 큰 작업 하나를 처리하는 파이썬 흐름 코드를 씁니다. 도구는 없고 코드만 답합니다(```python 울타리 하나).

쓸 수 있는 함수와 변수
- TASK : 작업 지시 원문(str). 지시를 옮겨 적지 말고 이 변수를 씁니다.
- agent(지시: str) -> str : 새 에이전트 하나가 작업 폴더에서 지시를 수행하고 답을 돌려줍니다(최대 {ANSWER_CHARS}자).
  에이전트는 파일을 읽고 쓰고 명령을 실행하고 웹을 쓸 수 있으며, 한 번에 {AGENT_MINUTES}분까지 일합니다.
  앞 에이전트의 대화는 모르므로 필요한 내용은 모두 지시에 적습니다. 에이전트가 만든 파일은 작업 폴더에 남아 다음 에이전트가 봅니다.
- agents(지시 목록: list[str]) -> list[str] : 순서대로 실행합니다(병렬이 아닙니다).
- log(문장: str) : 기록을 남깁니다.

규칙
- 마지막에 `result` 변수에 사용자에게 갈 최종 답(글)을 넣습니다.
- import를 쓰지 않습니다. `__`로 시작하는 이름을 쓰지 않습니다. 파일을 직접 열 수 없습니다.
- 쓸 수 있는 내장 함수: {", ".join(SAFE_BUILTINS)}
- 상한: 에이전트 {MAX_AGENTS}번, 환산 ${MAX_COST_USD:g}, {MAX_SECONDS // 60}분(코드 작성 비용 포함). 나눌 필요가 없는 일은 에이전트 한 번으로 끝냅니다.
- 작업 지시가 요구한 답의 형식은 result에도 그대로 지킵니다.
- 완료 여부를 글자 수나 단어 포함으로 판정하지 않는다. 결과를 확인한 에이전트의 판단을 따르고, 확인하지 못했으면 `완료: 아니오`로 쓴다."""
