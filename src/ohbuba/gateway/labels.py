"""대화 표시(2F-54 PR 4): 카드와 알림에 어느 대화의 것인지 보이는 짧은 이름. 코드가 만든다(모델이 정하지 않는다)."""

from __future__ import annotations

LABEL_CHARS = 12  # 대화 제목 앞 12자
SHORT_ID_CHARS = 6  # 제목이 없을 때 쓰는 짧은 번호


def conversation_label(title: str, conversation_id: str) -> str:
    """대화 제목 앞 12자. 제목이 없으면 대화 번호 앞 6자."""
    text = " ".join((title or "").split())[:LABEL_CHARS]
    return text or (conversation_id or "")[:SHORT_ID_CHARS]
