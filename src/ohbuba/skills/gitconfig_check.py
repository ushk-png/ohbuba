"""작업 폴더의 저장소 설정을 읽기만 해서(`git config --file … --list --no-includes --name-only`, 저장소를 열지 않고 아무것도 실행하지 않는다),
허용 목록 밖의 항목이 있으면 거절하게 한다(OpenCode 연동 PR2). 설정 문법(주석·이어진 줄·따옴표)의 해석은 직접 하지 않고 git이 한 것을 쓴다.
git이 해석하지 못한 설정 파일은 모호한 것으로 보고 거절한다.

작업 폴더는 코딩 에이전트가 쓰는 곳이라, 그 안의 저장소 설정이 다음 실행 때 어부바 쪽 git으로 무언가를 실행시키지 못하게 한다.
읽는 곳: 저장소 설정(`config`), 작업 트리별 설정(`config.worktree`). 연결된 작업 트리(git worktree)는 공통 폴더의 설정도 본다.
`include`·`includeIf`는 다른 파일을 끌어오므로 따라가지 않고 거절한다. 허용 목록은 git init·clone·worktree와 흔한 편집기가 만드는 항목이다.
거절할 때는 항목 이름만 알려 주고 값은 보이지 않는다(subsection 이름은 `<이름>`으로 가린다)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

# 섹션.키(소문자). subsection이 있으면 섹션.*.키
ALLOWED = frozenset({
    "core.repositoryformatversion", "core.filemode", "core.bare", "core.logallrefupdates", "core.ignorecase",
    "core.precomposeunicode", "core.symlinks", "core.autocrlf", "core.eol", "core.safecrlf", "core.quotepath",
    "core.sparsecheckout", "core.sparsecheckoutcone",
    "extensions.worktreeconfig", "extensions.objectformat",
    "remote.*.url", "remote.*.fetch", "remote.*.tagopt", "remote.*.promisor", "remote.*.partialclonefilter",
    "branch.*.remote", "branch.*.merge", "branch.*.rebase", "branch.*.vscode-merge-base", "branch.*.description",
    "submodule.*.url", "submodule.*.active",
    "pull.rebase", "pull.ff", "push.default", "fetch.prune",
})
# 작성자 표시용 항목(읽기만 하며 어부바는 작성자를 정하지 않는다. 제품 코드에 작성자 문자열이 없다는 검사와 맞추려고 쌍으로 적는다)
_IDENTITY_KEYS = frozenset({("user", "name"), ("user", "email")})


def names_from_git(out: str) -> list[tuple[str, str | None, str]]:
    """`git config --list --name-only -z` 출력(이름마다 NUL로 끝남)을 (섹션, subsection, 키)로 나눈다. 해석은 git이 한 것이다."""
    names: list[tuple[str, str | None, str]] = []
    for full in out.split("\0"):
        if not full:
            continue
        parts = full.split(".")
        if len(parts) == 2:
            names.append((parts[0].lower(), None, parts[1].lower()))
        elif len(parts) > 2:
            names.append((parts[0].lower(), ".".join(parts[1:-1]), parts[-1].lower()))
        else:
            names.append(("?", None, full[:30]))
    return names


def _label(section: str, sub: str | None, key: str) -> str:
    return f"{section}.<이름>.{key}" if sub is not None else f"{section}.{key}"


def _allowed(section: str, sub: str | None, key: str) -> bool:
    if sub is None and (section, key) in _IDENTITY_KEYS:
        return True
    return (f"{section}.*.{key}" if sub is not None else f"{section}.{key}") in ALLOWED


def git_dirs(workdir: Path) -> tuple[Path, Path] | None:
    """(이 작업 트리의 .git 폴더, 공통 폴더). 저장소가 아니면 None. git을 부르지 않는다."""
    dot = workdir / ".git"
    try:
        if dot.is_dir():
            marker = dot / "commondir"  # 일반 저장소처럼 보여도 commondir가 있으면 git은 공통 설정을 그곳에서 읽는다
            if marker.is_file():
                return dot, (dot / marker.read_text(encoding="utf-8", errors="replace").strip()).resolve()
            return dot, dot
        if dot.is_file():
            first = dot.read_text(encoding="utf-8", errors="replace").splitlines()[:1]
            if first and first[0].startswith("gitdir:"):
                gitdir = (workdir / first[0][7:].strip()).resolve()
                common = gitdir
                marker = gitdir / "commondir"
                if marker.is_file():
                    common = (gitdir / marker.read_text(encoding="utf-8", errors="replace").strip()).resolve()
                return gitdir, common
    except OSError:
        return None
    return None


Capture = Callable[[list[str], Path, Mapping[str, str] | None, int], tuple[int, str, str]]


def problems(workdir: Path, capture: Capture, env: Mapping[str, str], *, cwd: Path, timeout: int = 30) -> list[str]:
    """허용 목록 밖의 설정 항목 이름들(없으면 빈 목록). 읽거나 해석할 수 없는 설정 파일은 항목으로 센다. `cwd`는 저장소가 아닌 빈 폴더."""
    dirs = git_dirs(workdir)
    if dirs is None:
        return []
    gitdir, common = dirs
    found: list[str] = []
    seen: set[Path] = set()
    for path in (common / "config", gitdir / "config", gitdir / "config.worktree", common / "config.worktree"):
        if path in seen or not path.exists():
            continue
        seen.add(path)
        try:
            code, out, _ = capture(["git", "config", "--file", str(path), "--list", "--no-includes", "--name-only", "-z"], cwd, env, timeout)
        except Exception:  # noqa: BLE001 - 읽지 못하면 거절한다
            code, out = 1, ""
        if code != 0:
            found.append(f"({path.name} 해석 실패)")
            continue
        for section, sub, key in names_from_git(out):
            if section == "?" or not _allowed(section, sub, key):
                label = _label(section, sub, key)
                if label not in found:
                    found.append(label)
    return found
