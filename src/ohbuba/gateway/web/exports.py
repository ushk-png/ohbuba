"""작업 복사본에 만들어진 결과 파일을 사용자가 받아 가는 길(Rev 1.4 B3).

만든 파일은 작업 복사본(숨김 폴더)에만 있다. 여기서는 그 안의 변경 파일만 보여 주고 내려받게 한다. 읽기만 하고
사용자의 다른 폴더에는 아무것도 쓰지 않는다. 경로 이탈(`..`, 절대 경로, 링크)은 모두 거절한다.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

MAX_FILES = 100
MAX_FILE_BYTES = 50 * 1024 * 1024
_BYPRODUCT_PARTS = ("__pycache__/", ".pytest_cache/", ".ruff_cache/")


def _root(session: Any) -> Path | None:
    wt = session.workspace.worktree
    if wt is None:
        return None
    origin = session.workspace.original_root.resolve()
    repo = wt.repo_root.resolve()
    try:
        prefix = origin.relative_to(repo)
    except ValueError:
        prefix = Path(".")
    return (wt.path / prefix).resolve()


def changed_files(session: Any) -> tuple[str, ...]:
    """작업 복사본에서 기준 커밋 뒤로 바뀌거나 새로 생긴 파일(작업 폴더 기준 상대 경로).

    한글 이름이 따옴표·8진수로 깨지지 않게 core.quotepath=false와 -z를 쓴다."""
    from ohbuba.gitutil import SubprocessGit

    wt = session.workspace.worktree
    root = _root(session)
    if wt is None or root is None:
        return ()
    git = SubprocessGit()
    diff = git.run(["-c", "core.quotepath=false", "diff", "--name-only", "-z", wt.base_commit, "--"], wt.path)
    new = git.run(["-c", "core.quotepath=false", "ls-files", "-o", "--exclude-standard", "-z"], wt.path)
    if diff.rc != 0 or new.rc != 0:
        return ()
    try:
        prefix = session.workspace.original_root.resolve().relative_to(wt.repo_root.resolve()).as_posix()
    except ValueError:
        prefix = ""
    prefix = "" if prefix == "." else prefix
    names: list[str] = []
    for raw in (diff.out + "\0" + new.out).split("\0"):
        rel = raw.strip().replace("\\", "/")
        if not rel or rel.startswith(".ohbuba/"):
            continue
        if prefix:
            if not rel.startswith(prefix + "/"):
                continue
            rel = rel[len(prefix) + 1:]
        if rel not in names:
            names.append(rel)
    return tuple(names)


def _is_binary(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return b"\0" in fh.read(2048)
    except OSError:
        return False


def _safe(root: Path, rel: str) -> Path | None:
    """작업 복사본 안의 일반 파일이면 경로, 아니면 None. `..`, 절대 경로, 링크, 폴더는 거절한다."""
    if not rel or rel.startswith(("/", "\\")) or ".." in Path(rel.replace("\\", "/")).parts:
        return None
    candidate = root / rel
    if candidate.is_symlink() or not candidate.is_file():
        return None
    try:
        candidate.resolve().relative_to(root)
    except ValueError:
        return None
    return candidate


def result_listing(session: Any, results: list[dict[str, str]]) -> list[dict[str, Any]]:
    """이번 실행의 결과 파일(`Response.files`)을 내려받기 목록으로. 부산물 구분은 커널이 정한 종류를 따른다."""
    kinds = {str(r.get("path", "")): str(r.get("kind", "")) for r in results}
    out = list_files(session, tuple(kinds))
    for item in out:
        if kinds.get(item["name"]) == "byproduct":
            item["byproduct"] = True
    return out


def list_files(session: Any, changed: tuple[str, ...] | None) -> list[dict[str, Any]]:
    root = _root(session)
    if root is None or not changed:
        return []
    out: list[dict[str, Any]] = []
    for rel in changed[:MAX_FILES]:
        path = _safe(root, rel)
        if path is None:
            continue
        size = path.stat().st_size
        binary = _is_binary(path)
        byproduct = any(part in rel + "/" or part in rel for part in _BYPRODUCT_PARTS) or (binary and not path.suffix)
        out.append({"name": rel, "size": size, "binary": binary, "byproduct": byproduct, "too_big": size > MAX_FILE_BYTES})
    return out


def read_file(session: Any, rel: str) -> tuple[str, bytes] | None:
    root = _root(session)
    if root is None:
        return None
    path = _safe(root, rel)
    if path is None or path.stat().st_size > MAX_FILE_BYTES:
        return None
    return path.name, path.read_bytes()


def make_zip(session: Any, names: list[str]) -> bytes | None:
    root = _root(session)
    if root is None:
        return None
    buf = io.BytesIO()
    count = 0
    total = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in names[:MAX_FILES]:
            path = _safe(root, rel)
            if path is None:
                continue
            total += path.stat().st_size
            if total > MAX_FILE_BYTES * 2:
                break
            zf.write(path, arcname=rel)
            count += 1
    return buf.getvalue() if count else None
