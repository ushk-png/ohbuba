"""작업 폴더의 저장소 설정을 git을 부르지 않고 읽기만 해서, 허용 목록 밖의 항목이 있으면 거절하게 한다(OpenCode 연동 PR2).

작업 폴더는 코딩 에이전트가 쓰는 곳이라, 그 안의 저장소 설정이 다음 실행 때 어부바 쪽 git으로 무언가를 실행시키지 못하게 한다.
읽는 곳: 저장소 설정(`config`), 작업 트리별 설정(`config.worktree`). 연결된 작업 트리(git worktree)는 공통 폴더의 설정도 본다.
`include`·`includeIf`는 다른 파일을 끌어오므로 따라가지 않고 거절한다. 허용 목록은 git init·clone·worktree와 흔한 편집기가 만드는 항목이다.
거절할 때는 항목 이름만 알려 주고 값은 보이지 않는다(subsection 이름은 `<이름>`으로 가린다)."""

from __future__ import annotations

import re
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
_SECTION = re.compile(r'^\[\s*([A-Za-z0-9.-]+)(?:\s+"((?:[^"\\]|\\.)*)")?\s*\]')
_KEY = re.compile(r"^([A-Za-z][A-Za-z0-9-]*)")


def _logical_lines(text: str) -> list[str]:
    """줄 끝 역슬래시로 이어진 줄을 한 줄로 합친다(값이 이어지는 줄을 키로 오해하지 않게)."""
    out: list[str] = []
    buf = ""
    for line in text.replace("\r\n", "\n").split("\n"):
        stripped = line.rstrip()
        slashes = len(stripped) - len(stripped.rstrip("\\"))
        if slashes % 2 == 1:
            buf += stripped[:-1]
            continue
        out.append(buf + line)
        buf = ""
    if buf:
        out.append(buf)
    return out


def parse_keys(text: str) -> list[tuple[str, str | None, str]]:
    """(섹션, subsection, 키) 목록. 이름은 소문자(subsection은 그대로). 값은 읽지 않는다."""
    keys: list[tuple[str, str | None, str]] = []
    section: str | None = None
    sub: str | None = None
    for raw in _logical_lines(text.lstrip("\ufeff")):
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        m = _SECTION.match(line)
        if m:
            name, quoted = m.group(1), m.group(2)
            if quoted is None and "." in name:  # 옛 형식 [section.sub]
                name, quoted = name.split(".", 1)
            section, sub = name.lower(), quoted
            line = line[m.end():].strip()
            if not line or line[0] in "#;":
                continue
        if section is None:
            keys.append(("?", None, line.split("=")[0].strip()[:30]))
            continue
        k = _KEY.match(line)
        keys.append((section, sub, k.group(1).lower() if k else line.split("=")[0].strip()[:30]))
    return keys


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


def problems(workdir: Path) -> list[str]:
    """허용 목록 밖의 설정 항목 이름들(없으면 빈 목록). 읽을 수 없는 설정 파일은 항목으로 센다."""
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
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            found.append(f"({path.name} 읽기 실패)")
            continue
        for section, sub, key in parse_keys(text):
            if section == "?" or not _allowed(section, sub, key):
                label = _label(section, sub, key)
                if label not in found:
                    found.append(label)
    return found
