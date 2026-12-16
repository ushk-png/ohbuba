"""한 커널의 스킬 실행 상태: 대화마다 고정한 목록, 이번 대화의 불러오기 횟수, 예약이 허용한 스킬, 검토 카드 호출."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ohbuba.skills.store import SkillStore


@dataclass
class SkillContext:
    store: SkillStore
    allowed: frozenset[str] | None = None  # 예약 실행: 지정한 스킬만(없으면 빈 집합)
    review: Callable[..., tuple[str, str]] | None = None  # 검토 카드(무인 실행이면 None)
    remote: Callable[[], bool] = lambda: False
    message: Callable[[], str] = lambda: ""
    previous_answer: Callable[[], str] = lambda: ""
    loaded: list[str] = field(default_factory=list)  # 이번 대화에서 불러온 스킬
    listed: tuple[str, ...] = ()  # 이번 대화의 목록에 넣은 이름(고정)
    block: str = ""
    mismatches: list[str] = field(default_factory=list)  # 예약 실행 기록에 남길 해시 불일치
    proposed: bool = False  # 이번 작업에서 저장 제안을 했나

    def new_conversation(self) -> None:
        self.loaded.clear()
        self.proposed = False

    def info(self) -> dict[str, Any]:
        return {"listed": list(self.listed), "loaded": list(self.loaded)}
