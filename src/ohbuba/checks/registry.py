"""검사 레지스트리. 정답 예와 오답 예가 없거나 기대와 다르면 등록하지 않는다."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from ohbuba.errors import OhbubaError

T = TypeVar("T")
Judge = Callable[[T], str | None]


class RegistrationError(OhbubaError):
    pass


@dataclass(frozen=True)
class RegisteredCheck(Generic[T]):
    name: str
    judge: Judge[T]


class CheckRegistry:
    def __init__(self) -> None:
        self._checks: dict[str, RegisteredCheck[Any]] = {}

    def register(
        self,
        name: str,
        judge: Judge[T],
        *,
        good: Sequence[T],
        bad: Sequence[T],
    ) -> RegisteredCheck[T]:
        if name in self._checks:
            raise RegistrationError(
                f"검사 `{name}`를 등록할 수 없음",
                "같은 이름의 검사가 이미 있습니다.",
                "다른 이름을 쓰세요.",
            )
        if len(good) < 1 or len(bad) < 1:
            raise RegistrationError(
                f"검사 `{name}`를 등록할 수 없음",
                "정답 예와 오답 예가 각각 하나 이상 필요합니다.",
                "맞는 예시와 틀린 예시를 함께 넘기세요.",
            )
        for index, example in enumerate(good, 1):
            failure = judge(example)
            if failure is not None:
                raise RegistrationError(
                    f"검사 `{name}`를 등록할 수 없음",
                    f"정답 예 {index}번이 실패했습니다: {failure}",
                    "판정 함수나 예시를 고친 뒤 다시 등록하세요. 시험을 약하게 만들지 마세요.",
                )
        for index, example in enumerate(bad, 1):
            if judge(example) is None:
                raise RegistrationError(
                    f"검사 `{name}`를 등록할 수 없음",
                    f"오답 예 {index}번을 잡지 못했습니다.",
                    "틀린 예시를 실패로 판정하게 고친 뒤 다시 등록하세요.",
                )
        registered = RegisteredCheck(name, judge)
        self._checks[name] = registered
        return registered

    def names(self) -> tuple[str, ...]:
        return tuple(self._checks)
