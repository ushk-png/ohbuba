"""대화 표시(2F-54 PR 4): 카드와 알림에 어느 대화의 것인지 보이는 짧은 이름. 코드가 만든다(모델이 정하지 않는다)."""

from __future__ import annotations

import os

LABEL_CHARS = 12  # 대화 제목 앞 12자
SHORT_ID_CHARS = 6  # 제목이 없을 때 쓰는 짧은 번호


def distinct_titles(items: list[tuple[str, str]]) -> list[str]:
    """(제목, 대화 번호) 목록 → 화면에 보일 이름. 앞부분이 같은 제목은 갈라지는 곳 뒤까지 보인다(제목이 없으면 번호 앞 6자)."""
    names = [" ".join(t.split()) or cid[:6] for t, cid in items]
    shown = []
    for i, name in enumerate(names):
        common = max((len(os.path.commonprefix([name, other])) for j, other in enumerate(names) if j != i), default=0)
        width = min(60, max(12, common + 6))
        shown.append(name if len(name) <= width else name[:width] + "…")
    return shown


def conversation_label(title: str, conversation_id: str) -> str:
    """대화 제목 앞 12자. 제목이 없으면 대화 번호 앞 6자."""
    text = " ".join((title or "").split())[:LABEL_CHARS]
    return text or (conversation_id or "")[:SHORT_ID_CHARS]
