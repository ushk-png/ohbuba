"""코드 수정은 git 작업 복사본(worktree)에서 한다. 결과는 패치로 보여 주고, 합치는 것은 사용자가 한다."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ohbuba.errors import ToolError
from ohbuba.gitutil import GitRunner


@dataclass(frozen=True)
class Worktree:
    path: Path  # 작업 복사본의 루트(저장소 전체)
    branch: str
    base_commit: str
    repo_root: Path  # 원본 저장소 루트
    origin_root: Path  # 원본의 작업 공간(저장소 루트이거나 그 하위 폴더)

    @property
    def effective_root(self) -> Path:
        """도구가 쓰는 작업 공간 루트(원본이 하위 폴더였다면 복사본의 같은 하위 폴더)."""
        return self.path / self.origin_root.relative_to(self.repo_root)


def _not_git() -> ToolError:
    return ToolError(
        "코드를 고칠 수 없음: git 저장소가 아니거나 첫 커밋이 없음",
        "코드 수정은 git 작업 복사본(worktree)에서만 합니다.",
        "재시도하지 말고 사용자에게 `git init`과 첫 커밋이 필요하다고 알리세요.",
    )


def create(git: GitRunner, origin_root: Path, session_id: str) -> Worktree:
    top = git.run(["rev-parse", "--show-toplevel"], origin_root)
    head = git.run(["rev-parse", "HEAD"], origin_root)
    if top.rc != 0 or head.rc != 0:
        raise _not_git()
    repo_root = Path(top.out.strip()).resolve()
    base = head.out.strip()
    sid = session_id[:8]
    path = repo_root / ".ohbuba" / "worktrees" / sid
    branch = f"ohbuba/{sid}"
    _exclude_local(git, repo_root)
    added = git.run(["worktree", "add", "-b", branch, str(path), base], repo_root)
    if added.rc != 0:
        raise ToolError(
            "작업 복사본(worktree)을 만들지 못함",
            (added.err or added.out).strip()[:300] or "git worktree add 실패",
            "재시도하지 말고 사용자에게 알리세요.",
        )
    return Worktree(path.resolve(), branch, base, repo_root, origin_root.resolve())


LOCAL_EXCLUDES = (".ohbuba/", "__pycache__/", "*.pyc")


def _exclude_local(git: GitRunner, repo_root: Path) -> None:
    """`.ohbuba/`와 파이썬 바이트코드 캐시를 저장소의 로컬 제외 목록에 넣는다(사용자의 .gitignore는 건드리지 않음).

    시험·린트가 남긴 `__pycache__`가 자동 커밋, 패치, 푸시에 섞이지 않게 한다. 이미 추적 중인 파일에는 영향이 없다."""
    where = git.run(["rev-parse", "--git-path", "info/exclude"], repo_root)
    if where.rc != 0:
        return
    exclude = Path(where.out.strip())
    if not exclude.is_absolute():
        exclude = repo_root / exclude
    existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    missing = [line for line in LOCAL_EXCLUDES if line not in existing.splitlines()]
    if missing:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        sep = "" if existing.endswith("\n") or not existing else "\n"
        exclude.write_text(f"{existing}{sep}" + "\n".join(missing) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class Patch:
    text: str
    files: int
    path: Path | None  # 저장한 패치 파일(비어 있으면 None)


def make_patch(git: GitRunner, wt: Worktree, session_id: str) -> Patch | None:
    """작업 복사본의 변경(새 파일 포함)을 기준 커밋과 비교한 패치. 변경이 없으면 None."""
    git.run(["add", "--intent-to-add", "--all"], wt.path)
    diff = git.run(["diff", "--no-color", wt.base_commit], wt.path)
    if diff.rc != 0:
        raise ToolError(
            "패치를 만들지 못함", diff.err.strip()[:300] or "git diff 실패", "사용자에게 알리세요."
        )
    if not diff.out.strip():
        return None
    files = git.run(["diff", "--name-only", wt.base_commit], wt.path).out.split()
    target = wt.origin_root / ".ohbuba" / "patches" / f"{session_id[:8]}.patch"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(diff.out, encoding="utf-8", newline="\n")
    return Patch(diff.out, len(files), target)


@dataclass(frozen=True)
class CommitResult:
    committed: bool
    error: str | None = None


def autocommit(git: GitRunner, wt: Worktree, message: str) -> CommitResult:
    """작업 복사본의 변경을 한 커밋으로 남긴다. 변경이 없으면 아무것도 안 한다.

    작성자는 사용자의 git 설정을 그대로 따른다(신원이나 작성자를 여기서 지정하지 않는다).
    `--no-verify`: 자동 커밋은 작업 중간 저장이라 사용자의 훅을 돌리지 않는다.
    """
    status = git.run(["status", "--porcelain"], wt.path)
    if status.rc != 0:
        return CommitResult(False, (status.err or status.out).strip()[:200] or "git status 실패")
    if not status.out.strip():
        return CommitResult(False)
    added = git.run(["add", "-A"], wt.path)
    if added.rc != 0:
        return CommitResult(False, (added.err or added.out).strip()[:200] or "git add 실패")
    done = git.run(["commit", "-q", "--no-verify", "-m", message], wt.path)
    if done.rc != 0:
        detail = (done.err or done.out).strip()[:200] or "git commit 실패"
        return CommitResult(False, f"자동 커밋 실패(git 사용자 설정이 필요할 수 있음): {detail}")
    return CommitResult(True)
