"""코딩 에이전트 결과 확인(OpenCode 연동 PR3). OpenCode가 말한 "끝났다"는 쓰지 않고, 어부바 코드가 작업 브랜치의 변경을 직접 읽어 본다.

시작 커밋과 지금 작업 트리를 비교해(커밋하지 않은 변경과 새 파일 포함) 다음을 찾는다. 걸리는 것은 차단이 아니라 사용자에게 보여 줄 결과 글이다.
- 범위: 작업 폴더 밖을 가리키는 링크나 하위 모듈(멈춤: 결과를 받지 않는다)
- 보호 항목: 승인·안전·종료·인증·설정 규칙·예산 코드의 변경(경고)
- 실행 지점: 저장소 훅, CI, 설치·실행 스크립트(경고)
- 의존성: 의존성·잠금 파일 변경(멈춤: 사용자에게 묻기 전에는 쓰지 않는다)
- 비밀·개인 정보: 더해진 줄에 비밀 모양이나 이메일·홈 경로(경고, 값은 보이지 않고 파일 이름만)
- 변경 규모: 파일 수와 줄 수(알림, 작업 계약에 숫자 한도가 없어 넘는지는 판정하지 않는다)
실행 중에 저장소 설정이 바뀌었으면 git을 부르지 않고 멈춘다. 시험·`ruff`는 여기서 돌리지 않는다(OpenCode가 쓴 코드를 실행하게 되므로 사용자 결정 사항). 값은 출력하지 않는다."""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ohbuba.safety import secrets
from ohbuba.skills import gitconfig_check

GitFn = Callable[[list[str], Path], tuple[int, str, str]]

UNTRACKED_MAX = 200_000  # 새 파일은 이만큼만 읽어 본다(바이트)
PROTECTED = (
    "src/ohbuba/safety/", "src/ohbuba/kernel/", "src/ohbuba/auth.py", "src/ohbuba/secret_store.py", "src/ohbuba/config_schema.py",
    "src/ohbuba/config_apply.py", "src/ohbuba/config_store.py", "src/ohbuba/pricing.py", "src/ohbuba/ledger.py",
)
EXEC_PREFIXES = (".github/", ".githooks/", "scripts/")
EXEC_NAMES = ("makefile", "setup.py", ".pre-commit-config.yaml")
EXEC_SUFFIXES = (".command", ".sh", ".bat", ".ps1")
DEP_NAMES = ("pyproject.toml", "pipfile", "pipfile.lock", "poetry.lock", "uv.lock", "package.json", "package-lock.json", "yarn.lock",
             "pnpm-lock.yaml", "setup.cfg")
_PERSONAL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+\.[A-Za-z]{2,}|/Users/[^/\s]+|/home/[^/\s]+|[A-Za-z]:\\Users\\[^\\\s]+")


@dataclass(frozen=True)
class Finding:
    level: str  # "stop"(사용자에게 묻기 전에는 쓰지 않음) / "warn" / "info"
    code: str
    text: str


def _is_dep(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    return name in DEP_NAMES or (name.startswith("requirements") and name.endswith(".txt"))


def _is_exec(path: str) -> bool:
    low = path.lower()
    return low.startswith(EXEC_PREFIXES) or low.rsplit("/", 1)[-1] in EXEC_NAMES or low.endswith(EXEC_SUFFIXES)


def _changed(git: GitFn, workdir: Path, start: str) -> tuple[list[str], list[str]] | None:
    """(바뀐 추적 파일, 새 파일). git이 실패하면 None."""
    a = git(["diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", "--no-textconv", start], workdir)
    b = git(["ls-files", "--others", "--exclude-standard", "-z"], workdir)
    if a[0] != 0 or b[0] != 0:
        return None
    return [p for p in a[1].split("\0") if p], [p for p in b[1].split("\0") if p]


def _added_text(git: GitFn, workdir: Path, start: str, new_files: list[str]) -> dict[str, str]:
    """파일 이름 → 더해진 줄(추적 파일은 diff의 `+` 줄, 새 파일은 앞부분 전체). 값은 이 안에서만 쓰고 내보내지 않는다."""
    out: dict[str, str] = {}
    code, text, _ = git(["diff", "-U0", "--no-color", "--no-renames", "--no-ext-diff", "--no-textconv", start], workdir)
    current = None
    if code == 0:
        for line in text.splitlines():
            if line.startswith("+++ "):
                current = line[6:] if line.startswith("+++ b/") else None
            elif current and line.startswith("+"):
                out[current] = out.get(current, "") + line[1:] + "\n"
    for rel in new_files:
        path = workdir / rel
        try:
            if path.is_symlink() or not path.is_file():
                continue
            with path.open("rb") as f:
                raw = f.read(UNTRACKED_MAX)
        except OSError:
            continue
        if b"\0" not in raw:
            out[rel] = raw.decode("utf-8", errors="replace")
    return out


def _count_lines(git: GitFn, workdir: Path, start: str) -> tuple[int, int]:
    code, text, _ = git(["diff", "--numstat", "-z", "--no-renames", "--no-ext-diff", "--no-textconv", start], workdir)
    added = removed = 0
    if code == 0:
        for row in text.split("\0"):
            parts = row.split("\t")
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                added += int(parts[0])
                removed += int(parts[1])
    return added, removed


def inspect(workdir: Path, start: str, *, git: GitFn, capture, env) -> list[Finding]:
    """작업 브랜치의 변경을 읽어 결과 글감을 만든다. `git`은 훅·설정 실행을 끈 git 호출, `capture`·`env`는 설정 파일 검사용."""
    with tempfile.TemporaryDirectory(prefix="ohbuba-gitcfg-") as neutral:
        unsafe = gitconfig_check.problems(workdir, capture, env, cwd=Path(neutral))
    if unsafe:
        return [Finding("stop", "config", "실행 중에 저장소 설정이 허용하지 않는 상태로 바뀌어 git 검사를 하지 않았습니다. 이 브랜치를 쓰지 마세요.")]
    changed = _changed(git, workdir, start)
    if changed is None:
        return [Finding("stop", "git", "변경 목록을 읽지 못해 결과를 확인하지 못했습니다. 이 브랜치를 쓰지 마세요.")]
    tracked, new = changed
    files = sorted(set(tracked) | set(new))
    found: list[Finding] = []
    root = workdir.resolve()
    outside = []
    for rel in files:
        path = workdir / rel
        try:
            if not path.resolve().is_relative_to(root):
                outside.append(rel)  # 밖을 가리키는 링크 등
        except OSError:
            outside.append(rel)
    if outside:
        found.append(Finding("stop", "scope", f"작업 폴더 밖을 가리키는 항목이 있어 결과를 받지 않습니다: {_names(outside)}"))
    for code, label, pick, level in (
        ("protected", "보호 항목(승인·안전·인증·설정·예산 코드) 변경", lambda p: p.startswith(PROTECTED), "warn"),
        ("exec", "실행 지점(저장소 훅·CI·설치·실행 스크립트) 변경", _is_exec, "warn"),
        ("deps", "의존성·잠금 파일 변경: 사용자가 승인하기 전에는 쓰지 마세요", _is_dep, "stop"),
    ):
        hit = [p for p in files if pick(p)]
        if hit:
            found.append(Finding(level, code, f"{label}: {_names(hit)}"))
    hooks = _hooks(workdir)
    if hooks:
        found.append(Finding("warn", "hooks", f"저장소 훅 파일이 있습니다(실행하지 않았습니다): {_names(hooks)}"))
    leaks, personal = [], []
    for rel, text in _added_text(git, workdir, start, new).items():
        if secrets.redact(text) != text:
            leaks.append(rel)
        if _PERSONAL.search(text):
            personal.append(rel)
    if leaks:
        found.append(Finding("warn", "secret", f"비밀 모양의 값이 더해졌습니다(값은 보이지 않음): {_names(leaks)}"))
    if personal:
        found.append(Finding("warn", "personal", f"이메일이나 홈 경로 같은 개인 정보 모양이 더해졌습니다(값은 보이지 않음): {_names(personal)}"))
    added, removed = _count_lines(git, workdir, start)
    found.append(Finding("info", "size", f"변경 {len(files)}개 파일(새 파일 {len(new)}개), 추적 파일 기준 +{added} −{removed}줄. 작업 계약에 숫자 한도가 없어 넘는지는 판정하지 않았습니다."))
    return found


def _hooks(workdir: Path) -> list[str]:
    hooks = workdir / ".git" / "hooks"
    try:
        return sorted(p.name for p in hooks.iterdir() if p.is_file() and not p.name.endswith(".sample")) if hooks.is_dir() else []
    except OSError:
        return []


def _names(paths: list[str], limit: int = 8) -> str:
    shown = ", ".join(paths[:limit])
    return shown + (f" 외 {len(paths) - limit}개" if len(paths) > limit else "")


def render(findings: list[Finding]) -> str:
    """도구 출력 앞에 붙일 글. 멈춤 → 경고 → 알림 순."""
    order = {"stop": 0, "warn": 1, "info": 2}
    mark = {"stop": "멈춤", "warn": "경고", "info": "알림"}
    lines = ["[결과 확인: 어부바 코드가 변경을 직접 읽은 것이며 OpenCode의 완료 보고와 무관합니다. 시험·ruff는 돌리지 않았습니다]"]
    lines += [f"- {mark[f.level]}: {f.text}" for f in sorted(findings, key=lambda f: order[f.level])]
    if any(f.level == "stop" for f in findings):
        lines.append("멈춤 항목이 있습니다. 사용자에게 알리고 허락받기 전에는 이 브랜치를 쓰거나 반영하지 마세요.")
    return "\n".join(lines) + "\n"
