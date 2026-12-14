from __future__ import annotations


class AttachmentError(Exception):
    """첨부를 받지 않는 이유(사용자에게 그대로 보여 준다)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
