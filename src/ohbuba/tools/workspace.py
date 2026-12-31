"""작업 공간: 도구가 읽을 수 있는 경로의 범위. 코드 수정이 시작되면 worktree로 옮겨 간다."""

from __future__ import annotations

import os
from pathlib import Path

from ohbuba import folders
from ohbuba import worktree as wt
from ohbuba.attachments.names import is_other_session_upload, is_upload_path
from ohbuba.errors import ToolError
from ohbuba.gitutil import GitRunner, SubprocessGit
from ohbuba.safety.pathcheck import is_within
from ohbuba.tools.fs import FileSystem, RealFileSystem, fs_error_to_tool_error


class Workspace:
    def __init__(self, roots: list[Path], fs: FileSystem | None = None,
                 git: GitRunner | None = None) -> None:
        self.fs = fs or RealFileSystem()
        self.git = git or SubprocessGit()
        self._origin = [self.fs.resolve(r) for r in roots]
        if not self._origin:
            raise ValueError("작업 공간 루트가 비어 있음")
        self.worktree: wt.Worktree | None = None

    @property
    def original_root(self) -> Path:
        return self._origin[0]

    @property
    def roots(self) -> list[Path]:
        """도구가 쓰는 루트. worktree가 있으면 그 안의 같은 위치."""
        if self.worktree is not None:
            return [self.worktree.effective_root, *self._origin[1:]]
        return list(self._origin)

    @property
    def primary(self) -> Path:
        return self.roots[0]

    def in_git(self) -> bool:
        """작업 공간이 첫 커밋이 있는 git 저장소인가(작업 복사본이 이미 있으면 그렇다)."""
        if self.worktree is not None:
            return True
        return self.git.run(["rev-parse", "HEAD"], self.original_root).rc == 0

    def ensure_worktree(self, session_id: str) -> Path:
        """코드를 고치기 전에 작업 복사본을 만든다(이미 있으면 그대로). 이후 모든 도구가 거기서 일한다."""
        if self.worktree is None:
            self.worktree = wt.create(self.git, self.original_root, session_id)
        return self.worktree.effective_root

    def _inside(self, path: Path) -> bool:
        for root in self.roots:
            try:
                path.relative_to(root)
            except ValueError:
                continue
            return True
        return False

    def _remap(self, real: Path) -> Path:
        """원본 작업 공간 안의 경로를 작업 복사본의 같은 위치로 옮긴다."""
        if self.worktree is not None:
            # 작업 복사본은 원본 폴더 안(.ohbuba/worktrees)에 있으므로, 이미 복사본 안이면 옮기지 않는다
            try:
                real.relative_to(self.worktree.path)
                return real
            except ValueError:
                pass
            try:
                return self.worktree.effective_root / real.relative_to(self.original_root)
            except ValueError:
                pass
        return real

    def extra_folder(self, raw: str | Path) -> folders.Folder | None:
        """raw가 작업 공간 밖이면서 설정의 접근 폴더 안이면 그 폴더. 가장 안쪽 폴더의 설정을 따른다."""
        try:
            candidate = Path(os.path.expanduser(str(raw)))
            real = self._remap(self.fs.resolve(candidate if candidate.is_absolute() else self.primary / candidate))
        except (OSError, ValueError, RuntimeError):
            return None
        if self._inside(real):
            return None
        found = [f for f in folders.active()
                 if str(Path(f.path).resolve()) == f.path and is_within(real, f.path)]  # 폴더가 링크로 바뀌면 쓰지 않는다
        return max(found, key=lambda f: len(f.path), default=None)

    def resolve(self, raw: str, *, allow_outside: bool = False, allow_uploads: bool = False,
                extra: str | None = None, uploads_session: str | None = None) -> Path:
        """모델이 준 경로를 실제 경로로 바꾼다. 작업 공간 밖이면 거절한다.

        allow_outside는 사용자가 승인 카드로 허락한 읽기에만 켠다(게이트가 정함).
        extra는 접근 폴더도 받는 호출만 켠다("read" 또는 "write"). 기본은 작업 공간만이다. uploads_session은 읽기 도구가 넘기는 지금
        대화의 세션 번호다: 첨부 보관 폴더에서는 그 세션 폴더만 읽고, 다른 세션 폴더는 allow_outside여도 거절한다."""
        if not raw or not raw.strip():
            raise ToolError(
                "경로가 비어 있음", "path는 빈 문자열일 수 없습니다.", "읽을 파일의 경로를 지정하세요."
            )
        candidate = Path(os.path.expanduser(raw)) if raw.startswith("~") else Path(raw)
        if not candidate.is_absolute():
            candidate = self.primary / candidate
        try:
            real = self._remap(self.fs.resolve(candidate))
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="경로를 확인", target=raw) from exc
        if allow_uploads and is_upload_path(real):
            if uploads_session is not None and is_other_session_upload(real, uploads_session):
                raise ToolError(
                    f"이 대화의 첨부가 아니라 읽을 수 없음: {raw}",
                    "첨부는 그것을 올린 대화의 폴더에서만 읽습니다.",
                    "재시도하지 말고, 필요하면 사용자에게 이 대화에 다시 첨부해 달라고 하세요.",
                )
            return real  # 첨부 보관 폴더는 읽기만 허용(쓰기·삭제 도구는 이 값을 켜지 않는다)
        folder = self.extra_folder(real) if extra else None
        if folder is not None:
            if extra == "read":
                return real
            if not folder.write:
                raise ToolError(
                    f"읽기만 허용한 폴더라 바꿀 수 없음: {raw}",
                    "설정의 접근 폴더에서 이 폴더는 쓰기가 꺼져 있습니다.",
                    "재시도하거나 셸로 바꾸지 말고, 필요하면 사용자에게 설정에서 쓰기를 켜 달라고 알리세요.",
                )
            if ".git" in (p.casefold() for p in real.parts[len(Path(folder.path).parts):]):
                raise ToolError(
                    f"접근 폴더의 .git 안은 바꿀 수 없음: {raw}",
                    "git 훅과 설정은 다음 git 명령 때 실행될 수 있습니다.",
                    "재시도하지 말고 사용자에게 알리세요.",
                )
            return real
        if not allow_outside and not self._inside(real):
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

    def display_original(self, path: Path) -> str:
        """원본 작업 공간 기준의 짧은 경로(패치 파일 위치처럼 원본 쪽에 만든 파일용)."""
        try:
            return path.resolve().relative_to(self.original_root).as_posix()
        except ValueError:
            return path.name


def refuse_unsafe_root(root: Path) -> None:
    """홈 폴더나 파일 시스템 루트 전체를 작업 공간으로 삼는 것을 막는다(0단계의 85분 멈춤 사례)."""
    real = root.resolve()
    if real == Path.home().resolve() or real == Path(real.anchor):
        raise ToolError(
            f"작업 공간으로 쓸 수 없는 폴더: {real.name or real.anchor}",
            "홈 폴더나 파일 시스템 루트 전체를 읽기 범위로 삼으면 위험하고 느립니다.",
            "프로젝트 폴더로 이동해 실행하거나 `--workspace 폴더`로 범위를 좁혀 지정하세요.",
        )
