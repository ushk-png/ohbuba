"""도구가 소유하는 상태: 읽기 캐시와 산출물 장부."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ReadCache:
    """수정 시각이 같으면 같은 파일을 다시 읽지 않기 위한 기록.

    "이미 읽은 내용"이라고 답해도 되는 것은 그 본문이 지금 대화에 있을 때뿐이다.
    대화에서 내용을 빼는 쪽(압축, 새 대화)이 여기의 기록도 지운다."""

    _full: dict[Path, int] = field(default_factory=dict)
    _reads: dict[Path, int] = field(default_factory=dict)

    def is_unchanged(self, path: Path, mtime_ns: int) -> bool:
        return self._full.get(path) == mtime_ns

    def mark_full(self, path: Path, mtime_ns: int) -> None:
        self._full[path] = mtime_ns

    def note_read(self, path: Path) -> int:
        """읽은 횟수를 올리고, 올리기 전의 횟수(0이면 처음 읽음)를 돌려준다."""
        before = self._reads.get(path, 0)
        self._reads[path] = before + 1
        return before

    def invalidate(self, path: Path) -> None:
        self._full.pop(path, None)

    def forget_contents(self) -> None:
        """대화에서 본문이 빠졌을 수 있다(압축): 다음 읽기는 내용을 다시 준다. 읽은 횟수는 남긴다."""
        self._full.clear()

    def clear(self) -> None:
        """새 대화: 아무것도 읽지 않은 상태로."""
        self._full.clear()
        self._reads.clear()


@dataclass
class ArtifactLog:
    """산출물 장부. 도구가 성공하면 도구가 직접 적는다. 다른 모듈은 읽기만 한다."""

    _entries: list[tuple[str, str]] = field(default_factory=list)

    def record(self, path: str, action: str) -> None:
        self._entries.append((path, action))

    def since(self, mark: int) -> list[tuple[str, str]]:
        """mark번째 뒤에 적힌 것."""
        return self._entries[mark:]

    def recent(self, n: int = 5) -> list[tuple[str, str]]:
        seen: dict[str, str] = {}
        for path, action in self._entries:
            seen.pop(path, None)
            seen[path] = action
        return list(seen.items())[-n:]

    def created(self) -> frozenset[str]:
        """이번 세션에서 도구가 새로 만든 파일(작업 공간 기준 상대 경로). 나중에 지워진 것은 뺀다."""
        made: set[str] = set()
        for path, action in self._entries:
            if action == "생성":
                made.add(path)
            elif action == "삭제":
                made.discard(path)
        return frozenset(made)
