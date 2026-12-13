"""오류는 무엇이, 왜, 다음에 무엇을 하면 되는지를 함께 담는다."""

from __future__ import annotations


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
