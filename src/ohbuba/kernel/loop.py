"""kernel 루프 최소판. 한 턴의 경로(지시서 3.1)를 하나로 고정해 따른다.

접수 → (미리 붙이기: 2단계) → 맥락 조립 → 모델 호출·기록 → 도구 실행 → 완료 검사 → 출구.
모델은 끝났다고 선언하지 못한다. 끝낼지는 완료 검사 목록과 출구가 정한다.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ohbuba.clock import Clock, SystemClock
from ohbuba.config import Config
from ohbuba.context import assemble
from ohbuba.errors import ModelError, OhbubaError
from ohbuba.kernel.exit import Outcome, Sink, StatusInfo, finish
from ohbuba.kernel.session import Session
from ohbuba.models.base import Model, ModelRequest
from ohbuba.observe import Observer
from ohbuba.tools.base import ToolEnv, ToolRegistry

# 완료 검사: 통과하면 None, 실패하면 모델에게 줄 실패 설명(문자열). 1단계의 목록은 비어 있다.
CompletionCheck = Callable[[Session], str | None]


@dataclass
class _RunState:
    run_id: int
    started: float
    calls: int = 0
    last_input_tokens: int | None = None
    slow_call: bool = False


@dataclass(frozen=True)
class _Ending:
    outcome: Outcome
    run_status: str
    text: str | None = None
    error: OhbubaError | None = None


class Kernel:
    def __init__(
        self,
        *,
        config: Config,
        model: Model,
        tools: ToolRegistry,
        observer: Observer,
        sink: Sink,
        session: Session,
        clock: Clock | None = None,
        checks: list[CompletionCheck] | None = None,
    ) -> None:
        self._config = config
        self._model = model
        self._tools = tools
        self._observer = observer
        self._sink = sink
        self._session = session
        self._clock = clock or SystemClock()
        self.completion_checks: list[CompletionCheck] = list(checks or [])
        self._env = ToolEnv(workspace=session.workspace)
        self._tool_defs = tools.definitions()  # 세션 중에 바꾸지 않는다

    # ------------------------------------------------------------ 한 턴
    def handle(self, user_message: str) -> None:
        """메시지 하나를 처리한다. 응답은 출구(finish)로만 나간다."""
        run = _RunState(
            run_id=self._observer.start_run(self._session.session_id),
            started=self._clock.monotonic(),
        )
        self._session.conversation.append({"role": "user", "content": user_message})
        ending = _Ending("error", "internal_error")
        try:
            ending = self._loop(run)
        except KeyboardInterrupt:
            self._observer.end_run(run.run_id, "interrupted")
            raise
        except Exception as exc:  # 버그도 출구를 거쳐 알린다
            ending = _Ending(
                "error",
                "internal_error",
                error=OhbubaError(
                    "내부 오류로 실행이 멈춤",
                    f"{type(exc).__name__}",
                    "사용자에게 알리고 기록(state.db)을 확인하세요.",
                ),
            )
        self._observer.end_run(run.run_id, ending.run_status)
        finish(
            self._sink,
            ending.outcome,
            self._status(run),
            text=ending.text,
            error=ending.error,
            limit_min=self._config.run_time_limit_min,
        )

    # ------------------------------------------------------------ 내부
    def _elapsed(self, run: _RunState) -> float:
        return self._clock.monotonic() - run.started

    def _over_limit(self, run: _RunState) -> bool:
        return self._elapsed(run) >= self._config.run_time_limit_min * 60

    def _status(self, run: _RunState) -> StatusInfo:
        return StatusInfo(
            run_id=run.run_id,
            calls=run.calls,
            run_seconds=self._elapsed(run),
            last_input_tokens=run.last_input_tokens,
            slow_call=run.slow_call,
        )

    def _time_limit(self, run: _RunState) -> _Ending:
        self._observer.record_event(run.run_id, "time_limit", f"elapsed={self._elapsed(run):.1f}s")
        return _Ending("time_limit", "time_limit")

    def _loop(self, run: _RunState) -> _Ending:
        session = self._session
        limit_sec = self._config.run_time_limit_min * 60
        while True:
            if self._over_limit(run):
                return self._time_limit(run)

            assembled = assemble(
                system_prompt=session.system_prompt,
                tools=self._tool_defs,
                conversation=session.conversation,
                profile=session.profile,
            )
            request = ModelRequest(
                messages=assembled.messages,
                tools=assembled.tools,
                conv_id=session.conv_id,
                model=self._config.model_name,
                purpose="chat",
                timeout_sec=max(1.0, limit_sec - self._elapsed(run)),
            )
            wall_start = self._clock.time()
            mono_start = self._clock.monotonic()
            try:
                response = self._model.complete(request)
            except ModelError as exc:
                if self._over_limit(run):
                    return self._time_limit(run)
                return _Ending("error", "model_error", error=exc)
            latency = self._clock.monotonic() - mono_start

            slow = latency >= self._config.slow_call_sec
            run.calls += 1
            run.last_input_tokens = response.usage.input_tokens
            if slow:
                run.slow_call = True
                self._observer.record_event(run.run_id, "slow_call", f"latency={latency:.1f}s")
            self._observer.record_call(
                run_id=run.run_id,
                session_id=session.session_id,
                conv_id=session.conv_id,
                purpose=request.purpose,
                model=request.model,
                started_at=wall_start,
                latency_sec=latency,
                usage=response.usage,
                tool_calls=len(response.tool_calls),
                slow=slow,
            )

            assistant: dict[str, Any] = {"role": "assistant", "content": response.text or ""}
            if response.reasoning_items:
                assistant["x_reasoning"] = list(response.reasoning_items)
            if response.tool_calls:
                assistant["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": c.arguments},
                    }
                    for c in response.tool_calls
                ]
            session.conversation.append(assistant)

            if response.tool_calls:
                # 1단계는 순차 실행: 여러 개가 와도 하나씩, 온 순서대로 실행하고 같은 순서로 덧붙인다.
                for index, call in enumerate(response.tool_calls):
                    if self._over_limit(run):
                        for skipped in response.tool_calls[index:]:
                            session.conversation.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": skipped.id,
                                    "content": "실행하지 않음: 실행 시간 상한에 닿았습니다.",
                                }
                            )
                        return self._time_limit(run)
                    result = self._tools.execute(call.name, call.arguments, self._env)
                    session.conversation.append(
                        {"role": "tool", "tool_call_id": call.id, "content": result.text}
                    )
                continue

            if not response.text:
                return _Ending(
                    "error",
                    "model_error",
                    error=ModelError(
                        "모델이 빈 응답을 돌려줌",
                        "텍스트도 도구 호출도 없는 응답입니다.",
                        "같은 요청을 한 번 다시 보내거나 사용자에게 알리세요.",
                    ),
                )
            failure = self._first_check_failure()
            if failure is not None:
                session.conversation.append(
                    {"role": "user", "content": f"[완료 검사 실패] {failure}"}
                )
                continue
            return _Ending("answer", "answered", text=response.text)

    def _first_check_failure(self) -> str | None:
        for check in self.completion_checks:
            failure = check(self._session)
            if failure is not None:
                return failure
        return None
