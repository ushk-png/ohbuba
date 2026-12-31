"""파일 시스템은 인터페이스 뒤에 둔다. 시험에서는 가짜로 바꾼다."""

from __future__ import annotations

import errno
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol

from ohbuba.errors import DISK_FULL_TEXT, ToolError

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


def fs_error_to_tool_error(exc: OSError, *, action: str, target: str) -> ToolError:
    """파일 시스템 OSError를 모델이 이어서 판단할 수 있는 ToolError로 바꾼다.

    호스트 절대 경로가 새지 않도록 exc.filename이나 str(exc)는 쓰지 않고, 호출자가 넘긴 표시용 target과
    errno/strerror만 사용한다.
    """
    code = "os_error"
    err = exc.errno
    if isinstance(exc, PermissionError) or err in (errno.EACCES, errno.EPERM):
        code = "permission_denied"
        what = f"권한이 없어 {action}할 수 없음: {target}"
        why = "파일 또는 폴더의 접근·쓰기 권한이 없습니다."
        nxt = "경로와 권한을 확인하거나, 쓰기 가능한 다른 위치를 쓰거나 사용자에게 알리세요."
    elif isinstance(exc, IsADirectoryError) or err == errno.EISDIR:
        code = "is_a_directory"
        what = f"디렉터리라 {action}할 수 없음: {target}"
        why = "지정한 경로가 파일이 아니라 디렉터리입니다."
        nxt = "파일 경로를 지정해 다시 호출하세요."
    elif isinstance(exc, NotADirectoryError) or err == errno.ENOTDIR:
        code = "not_a_directory"
        what = f"경로 중간이 디렉터리가 아니라 {action}할 수 없음: {target}"
        why = "경로의 상위 항목 중 디렉터리가 아닌 파일이 있습니다."
        nxt = "상위 경로를 확인해 올바른 경로로 다시 호출하세요."
    elif isinstance(exc, FileNotFoundError) or err == errno.ENOENT:
        code = "file_not_found"
        what = f"경로를 찾을 수 없어 {action}할 수 없음: {target}"
        why = "파일이나 상위 폴더가 존재하지 않습니다."
        nxt = "files_search로 경로를 확인한 뒤 다시 호출하세요."
    elif isinstance(exc, FileExistsError) or err == errno.EEXIST:
        code = "file_exists"
        what = f"같은 경로가 이미 있어 {action}할 수 없음: {target}"
        why = "대상 위치에 이미 파일이나 폴더가 존재합니다."
        nxt = "다른 경로를 지정하거나 기존 항목을 먼저 확인하세요."
    elif err == errno.EROFS:
        code = "read_only_fs"
        what = f"읽기 전용 파일 시스템이라 {action}할 수 없음: {target}"
        why = "이 위치는 읽기 전용으로 마운트되어 있어 변경할 수 없습니다."
        nxt = "쓰기 가능한 다른 위치에 작업하거나 사용자에게 알리세요."
    elif err == errno.ENOSPC:
        code = "disk_full"
        what = f"디스크 공간이 부족해 {action}할 수 없음: {target}"
        why = DISK_FULL_TEXT
        nxt = "불필요한 파일을 정리하거나 사용자에게 알리세요."
    elif err == errno.ENAMETOOLONG:
        code = "name_too_long"
        what = f"경로 이름이 너무 길어 {action}할 수 없음: {target}"
        why = "운영체제가 허용하는 경로·파일 이름 길이를 넘었습니다."
        nxt = "더 짧은 경로 또는 파일 이름을 지정하세요."
    elif err == errno.ELOOP:
        code = "symlink_loop"
        what = f"심볼릭 링크가 순환해 {action}할 수 없음: {target}"
        why = "경로의 심볼릭 링크가 서로를 가리켜 끝없이 이어집니다."
        nxt = "실제 파일이나 폴더 경로를 직접 지정하세요."
    else:
        detail = f": {exc.strerror}" if exc.strerror else ""
        what = f"파일 시스템 오류로 {action}할 수 없음: {target}"
        why = f"운영체제 오류({type(exc).__name__}{detail})가 발생했습니다."
        nxt = "경로와 파일 상태를 확인하거나 다른 방법을 시도하고, 필요하면 사용자에게 알리세요."
    tool_err = ToolError(what, why, nxt)
    tool_err.code = code  # type: ignore[attr-defined]
    return tool_err
