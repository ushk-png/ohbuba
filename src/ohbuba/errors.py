"""오류는 무엇이, 왜, 다음에 무엇을 하면 되는지를 함께 담는다."""

from __future__ import annotations

import errno


class OhbubaError(Exception):
    def __init__(self, what: str, why: str, next_step: str) -> None:
        super().__init__(what)
        self.what = what
        self.why = why
        self.next_step = next_step

    def format(self) -> str:
        return f"오류: {self.what}\n이유: {self.why}\n다음: {self.next_step}"

    def __str__(self) -> str:
        return self.format()


class ConfigError(OhbubaError):
    pass


class ModelError(OhbubaError):
    pass


class ToolError(OhbubaError):
    pass


DISK_FULL_TEXT = "디스크 공간이 부족합니다. 파일을 정리해 공간을 만든 뒤 다시 시도하세요."


def is_disk_full(exc: BaseException) -> bool:
    """디스크가 가득 차서 난 오류인가(OSError ENOSPC, SQLite "disk is full")."""
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return True
    return "disk is full" in str(exc).lower()


class ConversationBusy(Exception):
    """작업이 실행 중이라 대화를 바꿀 수 없다."""
