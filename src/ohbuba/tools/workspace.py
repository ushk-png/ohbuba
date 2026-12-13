"""작업 공간: 도구가 읽을 수 있는 경로의 범위."""

from __future__ import annotations

import os
from pathlib import Path

from ohbuba.errors import ToolError
from ohbuba.tools.fs import FileSystem, RealFileSystem


class Workspace:
    def __init__(self, roots: list[Path], fs: FileSystem | None = None) -> None:
        self.fs = fs or RealFileSystem()
        self.roots = [self.fs.resolve(r) for r in roots]
        if not self.roots:
            raise ValueError("작업 공간 루트가 비어 있음")

    @property
    def primary(self) -> Path:
        return self.roots[0]

    def _inside(self, path: Path) -> bool:
        for root in self.roots:
            try:
                path.relative_to(root)
            except ValueError:
                continue
            return True
        return False

    def resolve(self, raw: str) -> Path:
        """모델이 준 경로를 실제 경로로 바꾼다. 작업 공간 밖이면 거절한다."""
        if not raw or not raw.strip():
            raise ToolError(
                "경로가 비어 있음", "path는 빈 문자열일 수 없습니다.", "읽을 파일의 경로를 지정하세요."
            )
        candidate = Path(os.path.expanduser(raw)) if raw.startswith("~") else Path(raw)
        if not candidate.is_absolute():
            candidate = self.primary / candidate
        real = self.fs.resolve(candidate)
        if not self._inside(real):
            raise ToolError(
                f"작업 공간 밖의 경로는 읽을 수 없음: {raw}",
                "읽기 범위는 작업 공간으로 제한되어 있습니다(심볼릭 링크로 나가는 경로 포함).",
                "재시도하지 말고 사용자에게 이 파일이 필요하다고 알리세요.",
            )
        return real

    def display(self, path: Path) -> str:
        """오류와 결과에 쓰는 짧은 경로(작업 공간 기준 상대 경로, 항상 `/` 구분)."""
        for root in self.roots:
            try:
                return path.relative_to(root).as_posix() or "."
            except ValueError:
                continue
        return str(path)


def refuse_unsafe_root(root: Path) -> None:
    """홈 폴더나 파일 시스템 루트 전체를 작업 공간으로 삼는 것을 막는다(0단계의 85분 멈춤 사례)."""
    real = root.resolve()
    if real == Path.home().resolve() or real == Path(real.anchor):
        raise ToolError(
            f"작업 공간으로 쓸 수 없는 폴더: {real.name or real.anchor}",
            "홈 폴더나 파일 시스템 루트 전체를 읽기 범위로 삼으면 위험하고 느립니다.",
            "프로젝트 폴더로 이동해 실행하거나 `--workspace 폴더`로 범위를 좁혀 지정하세요.",
        )
