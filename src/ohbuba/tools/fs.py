"""파일 시스템은 인터페이스 뒤에 둔다. 시험에서는 가짜로 바꾼다."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol

# 검색에서 건너뛰는 폴더(의존성, 빌드 산출물, 버전 관리와 ohbuba 자신의 폴더)
SKIP_DIRS = frozenset(
    {".git", ".ohbuba", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache",
     ".pytest_cache", ".ruff_cache", ".tox", "dist", "build"}
)


class FileSystem(Protocol):
    def resolve(self, path: Path) -> Path:
        """심볼릭 링크를 따라간 실제 경로."""

    def is_file(self, path: Path) -> bool: ...

    def is_dir(self, path: Path) -> bool: ...

    def read_bytes(self, path: Path) -> bytes: ...

    def write_bytes(self, path: Path, data: bytes) -> None: ...

    def mtime_ns(self, path: Path) -> int: ...

    def delete(self, path: Path) -> None: ...

    def walk_files(self, root: Path) -> Iterator[Path]:
        """root 아래 일반 파일을 정렬된 순서로. 심볼릭 링크와 SKIP_DIRS는 건너뛴다."""


class RealFileSystem:
    def resolve(self, path: Path) -> Path:
        return path.resolve()

    def is_file(self, path: Path) -> bool:
        return path.is_file()

    def is_dir(self, path: Path) -> bool:
        return path.is_dir()

    def read_bytes(self, path: Path) -> bytes:
        return path.read_bytes()

    def write_bytes(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def delete(self, path: Path) -> None:
        path.unlink()

    def mtime_ns(self, path: Path) -> int:
        return path.stat().st_mtime_ns

    def walk_files(self, root: Path) -> Iterator[Path]:
        if root.is_file():
            yield root
            return
        for current, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS
                             and not os.path.islink(os.path.join(current, d)))
            for name in sorted(files):
                full = os.path.join(current, name)
                if not os.path.islink(full):
                    yield Path(full)
