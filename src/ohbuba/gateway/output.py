"""채널로 나가는 출력의 마지막 단계: 비밀 가리기(전체 텍스트에 한 번) → 채널 길이 한도에 맞춰 나누기."""

from __future__ import annotations

from ohbuba.safety.secrets import redact


def split_text(text: str, limit: int | None) -> list[str]:
    """줄바꿈, 공백 순으로 가까운 곳에서 나눈다. 한도가 없으면 통째로 한 조각이다."""
    if limit is None or limit <= 0 or len(text) <= limit:
        return [text]
    parts: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(rest[:cut])
        rest = rest[cut:].lstrip("\n") if cut != limit else rest[cut:]
    if rest:
        parts.append(rest)
    return parts


def render_for_channel(text: str, limit: int | None) -> list[str]:
    """비밀 가리기는 나누기 전의 전체 텍스트에 적용한다. 조각 경계에 걸친 비밀을 놓치지 않기 위해서다."""
    return split_text(redact(text), limit)
