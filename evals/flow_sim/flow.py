"""흐름 코드 실행기: agent, agents, log와 상한. 모델이 쓴 코드는 좁힌 이름공간에서만 돈다.

import, `__`로 시작하는 이름·속성은 실행 전에 거절한다. 이것은 평가 폴더의 실수 막이이며 보안 경계가 아니다
(모델 호출 전체는 run.py가 격리 환경 안에서 돌린다).
"""

from __future__ import annotations

import ast
import re
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

MAX_AGENTS = 8
MAX_COST_USD = 1.0
MAX_SECONDS = 25 * 60
ANSWER_CHARS = 4000
SAFE_BUILTINS = ("abs all any bool chr dict divmod enumerate filter float format frozenset int isinstance iter len list "
                 "map max min next ord pow print range repr reversed round set slice sorted str sum tuple zip "
                 "Exception ValueError KeyError IndexError TypeError RuntimeError").split()


class LimitReached(RuntimeError):
    """흐름 상한(에이전트 수, 비용, 시간). 흐름 코드가 잡아도 다음 호출에서 다시 난다."""


@dataclass
class Flow:
    """run_agent(지시, 남은 비용, 남은 초) -> (답, 비용). 상한은 여기 한 곳에서만 본다."""

    run_agent: Callable[[str, float, float], tuple[str, float]]
    max_agents: int = MAX_AGENTS
    max_cost: float = MAX_COST_USD
    max_seconds: float = MAX_SECONDS
    clock: Callable[[], float] = time.monotonic
    calls: int = 0
    cost: float = 0.0
    logs: list[str] = field(default_factory=list)
    stopped: str = ""

    def __post_init__(self) -> None:
        self.started = self.clock()

    def agent(self, prompt: str) -> str:
        left_cost = self.max_cost - self.cost
        left_time = self.max_seconds - (self.clock() - self.started)
        reason = ("에이전트 수" if self.calls >= self.max_agents else
                  "비용" if left_cost <= 0 else "시간" if left_time < 60 else "")
        if reason:
            self.stopped = reason
            raise LimitReached(f"흐름 상한에 닿음: {reason}")
        self.calls += 1
        text, cost = self.run_agent(str(prompt), left_cost, left_time)
        self.cost += cost
        return text[:ANSWER_CHARS]

    def agents(self, prompts: list[str]) -> list[str]:
        return [self.agent(p) for p in prompts]

    def log(self, text: str) -> None:
        self.logs.append(str(text)[:1000])


def extract_code(text: str) -> str:
    """답에 코드 울타리가 있으면 첫 울타리 안, 없으면 전체. 닫는 울타리는 줄 맨 앞의 ```만 인정한다
    (코드 안 문자열에 ```가 있어도 거기서 자르지 않는다). 줄 맨 앞의 닫는 울타리가 없으면 첫 ```까지로 읽는다."""
    text = text or ""
    found = (re.search(r"```(?:python)?[ \t]*\n(.*?)^```[ \t]*$", text, re.DOTALL | re.MULTILINE)
             or re.search(r"```(?:python)?[ \t]*\n(.*?)```", text, re.DOTALL))
    return (found.group(1) if found else text).strip() + "\n"


def rejected(code: str) -> str:
    """실행하지 않을 이유. 없으면 빈 글."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return f"문법 오류: {exc.msg} (줄 {exc.lineno})"
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return "import 사용"
        name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
        if name.startswith("__"):
            return f"__ 이름 사용: {name}"
    return ""


def execute(code: str, flow: Flow, task: str) -> tuple[str | None, str]:
    """(result, 오류). 성공이면 오류가 빈 글이다. task는 흐름 코드의 TASK 변수다."""
    why = rejected(code)
    if why:
        return None, why
    import builtins

    scope: dict[str, Any] = {"__builtins__": {n: getattr(builtins, n) for n in SAFE_BUILTINS},
                             "agent": flow.agent, "agents": flow.agents, "log": flow.log, "TASK": task}
    scope["__builtins__"]["print"] = lambda *a, **k: flow.log(" ".join(map(str, a)))
    try:
        exec(compile(code, "<flow>", "exec"), scope)  # noqa: S102 - 평가 대상 코드
    except Exception as exc:  # noqa: BLE001 - 흐름의 모든 오류를 결과로 남긴다
        line = next((f.lineno for f in reversed(traceback.extract_tb(exc.__traceback__)) if f.filename == "<flow>"), 0)
        return None, f"{type(exc).__name__}: {exc} (줄 {line})"
    result = scope.get("result")
    if not isinstance(result, str) or not result.strip():
        return None, "result 변수에 글이 없음"
    return result, ""


WRITER_SYSTEM = f"""당신은 작업 하나를 처리하는 파이썬 흐름 코드를 씁니다. 도구는 없고 코드만 답합니다(```python 울타리 하나).

쓸 수 있는 함수와 변수
- TASK : 작업 지시 원문(str). 지시를 옮겨 적지 말고 이 변수를 씁니다.
- agent(지시: str) -> str : 새 에이전트 하나가 작업 폴더에서 지시를 수행하고 답을 돌려줍니다(최대 {ANSWER_CHARS}자).
  에이전트는 파일을 읽고 고칠 수 있습니다. 앞 에이전트의 대화는 모르므로 필요한 내용은 모두 지시에 적습니다.
- agents(지시 목록: list[str]) -> list[str] : 순서대로 실행합니다(병렬이 아닙니다).
- log(문장: str) : 기록을 남깁니다.

규칙
- 마지막에 `result` 변수에 사용자에게 갈 최종 답(글)을 넣습니다.
- import를 쓰지 않습니다. `__`로 시작하는 이름을 쓰지 않습니다. 파일을 직접 열 수 없습니다.
- 쓸 수 있는 내장 함수: {", ".join(SAFE_BUILTINS)}
- 상한: 에이전트 {MAX_AGENTS}번, 환산 ${MAX_COST_USD:g}, {MAX_SECONDS // 60}분. 나눌 필요가 없는 일은 에이전트 한 번으로 끝냅니다.
- 작업 지시가 요구한 답의 형식은 result에도 그대로 지킵니다.
- 완료 여부를 글자 수나 단어 포함으로 판정하지 않는다. 결과를 확인한 에이전트의 판단을 따르고, 확인하지 못했으면 `완료: 아니오`로 쓴다."""
