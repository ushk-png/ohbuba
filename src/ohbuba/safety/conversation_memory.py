"""읽은 글·비밀 값 기억을 대화별로 나눠 가진다(2F-54 PR 8a-3).

`Provenance`(읽은 글 창)와 `SecretValues`(비밀 경로의 값)는 원래 프로세스 하나가 한 개씩 가졌다. 상한 2에서 대화 B의
읽기가 A의 오래된 글을 밀어내거나 A의 비밀 값이 B의 요청에 걸리지 않게, 대화 번호로 나눠 가진다. 부르는 쪽은 그대로
`note`·`check`를 부르고, 대리자(`PerConversation`)가 지금 대화(`conversation_fn`)의 객체로 넘긴다.

가장 최근에 쓴 `KEEP_CONVERSATIONS`개 대화의 기억만 유지하고 나머지는 푼다(메모리 증가 방지, 설정 항목 없음).
푼 대화를 다시 열면 읽은 글 감시가 빈 채로 시작한다(한계, 보고서에 적었다). 영구 삭제도 `forget`으로 푼다."""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

KEEP_CONVERSATIONS = 4  # 기억을 유지하는 가장 최근 대화의 수


class ConversationMemory:
    """대화 번호의 최근 사용 순서(LRU)를 한 곳에서 정하고, 이 순서에서 밀린 대화의 기억을 모든 대리자에서 푼다."""

    def __init__(self, conversation_fn: Callable[[], str], keep: int = KEEP_CONVERSATIONS) -> None:
        self._conversation_fn = conversation_fn
        self._keep = keep
        self._order: OrderedDict[str, None] = OrderedDict()
        self._members: list[PerConversation] = []
        self._lock = threading.RLock()  # 순서와 대리자 사전을 여러 스레드가 함께 고치므로 하나의 잠금으로 묶는다

    def wrap(self, factory: Callable[[], Any], cls: type[PerConversation] | None = None) -> PerConversation:
        member = (cls or PerConversation)(self, factory)
        with self._lock:
            self._members.append(member)
        return member

    def current(self) -> str:
        return self._conversation_fn()

    def touch(self, cid: str) -> None:
        """이 대화를 가장 최근에 쓴 것으로 올리고, 유지 수를 넘으면 가장 오래 안 쓴 대화를 푼다."""
        with self._lock:
            self._order[cid] = None
            self._order.move_to_end(cid)
            while len(self._order) > self._keep:
                old, _ = self._order.popitem(last=False)
                for member in self._members:
                    member.drop(old)

    def forget(self, cid: str) -> None:
        """한 대화의 기억을 모두 푼다(영구 삭제)."""
        with self._lock:
            self._order.pop(cid, None)
            for member in self._members:
                member.drop(cid)

    def live(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._order)


class PerConversation:
    """대화 번호별 객체를 돌려주는 대리자. 모르는 이름은 지금 대화의 객체로 넘긴다."""

    def __init__(self, memory: ConversationMemory, factory: Callable[[], Any]) -> None:
        self._memory = memory
        self._factory = factory
        self._items: dict[str, Any] = {}

    def get(self) -> Any:
        cid = self._memory.current()
        with self._memory._lock:
            self._memory.touch(cid)
            item = self._items.get(cid)
            if item is None:
                item = self._items[cid] = self._factory()
            return item

    def drop(self, cid: str) -> None:
        self._items.pop(cid, None)

    def all(self) -> list[Any]:
        """유지 중인 모든 대화의 객체(순서를 바꾸지 않는다)."""
        with self._memory._lock:
            return list(self._items.values())

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") or name in ("_memory", "_factory", "_items"):
            raise AttributeError(name)
        return getattr(self.get(), name)


class AllValuesMasker(PerConversation):
    """`SecretValues`용: 카드 판정은 지금 대화의 값으로 하되, 글에서 값을 가리는 일은 유지 중인 모든 대화의 값으로 한다
    (다른 대화에서 읽은 비밀 값이 감사 기록에 원문으로 남지 않게)."""

    def mask(self, text: str) -> str:
        for item in self.all():
            text = item.mask(text)
        return text
