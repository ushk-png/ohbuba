"""출구 함수. 모든 응답은 이 모듈의 finish()로만 나간다.

sink.deliver()를 부르는 곳은 이 파일 하나뿐이다(tests/test_exit_static.py가 지킨다).
반복 방지나 오류 처리 같은 다른 장치도 이 출구를 우회해 답을 낼 수 없다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from ohbuba.errors import OhbubaError

Outcome = Literal["answer", "time_limit", "error"]


@dataclass(frozen=True)
class StatusInfo:
    run_id: int
    calls: int
    run_seconds: float
    last_input_tokens: int | None
    slow_call: bool


@dataclass(frozen=True)
class Response:
    outcome: Outcome
    text: str
    status: str


class Sink(Protocol):
    def deliver(self, response: Response) -> None: ...


def format_status(info: StatusInfo) -> str:
    parts = [f"호출 {info.calls}회", f"{info.run_seconds:.1f}초"]
    if info.last_input_tokens is not None:
        parts.append(f"직전 입력 {info.last_input_tokens:,}토큰")
    if info.slow_call:
        parts.append("느린 응답")
    return " · ".join(parts)


def finish(
    sink: Sink,
    outcome: Outcome,
    status: StatusInfo,
    *,
    text: str | None = None,
    error: OhbubaError | None = None,
    limit_min: float | None = None,
) -> Response:
    """응답을 조립해 내보내고 상태 줄을 갱신한다. 이 함수만 sink.deliver를 부른다."""
    if outcome == "answer":
        body = text or ""
    elif outcome == "time_limit":
        body = (
            f"실행 시간 상한({limit_min:g}분)에 닿아 코드가 실행을 멈췄습니다. "
            f"기록: run #{status.run_id}.\n"
            "다음: 요청을 더 작게 나누어 다시 시키거나, 필요하면 설정의 run_time_limit_min을 조정하세요."
        )
    else:
        body = error.format() if error is not None else "오류: 알 수 없는 오류"
    response = Response(outcome=outcome, text=body, status=format_status(status))
    sink.deliver(response)
    return response
