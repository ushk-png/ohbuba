"""1단계 기본 도구 목록."""

from __future__ import annotations

from ohbuba.tools.base import ToolRegistry
from ohbuba.tools.files_read import FilesRead


def default_registry() -> ToolRegistry:
    return ToolRegistry([FilesRead()])
