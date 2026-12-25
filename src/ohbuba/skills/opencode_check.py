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
    "src/ohbuba/skills/opencode_check.py", "src/ohbuba/skills/gitconfig_check.py", "src/ohbuba/skills/opencode_runner.py",  # 검사기 자신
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


_DIFF = ["--no-color", "--no-renames", "--no-ext-diff", "--no-textconv", "--text"]  # -diff 속성이 붙은 파일도 글로 읽는다
NOISE = {"__pycache__", ".venv", "venv", "node_modules", ".pytest_cache", ".ruff_cache", ".mypy_cache"}  # 무시 규칙에 걸린 흔한 부산물
MAX_FILES = 500  # 파일마다 git diff를 부르므로 이만큼까지만 본문을 읽는다


def _ok(result: tuple[int, str, str], what: str) -> str:
    if result[0] != 0:
        raise RuntimeError(what)
    return result[1]


def _names(paths: list[str], limit: int = 8) -> str:
    shown = ", ".join(paths[:limit])
    return shown + (f" 외 {len(paths) - limit}개" if len(paths) > limit else "")


def _split(text: str) -> list[str]:
    return [p for p in text.split("\0") if p]


def _noise(rel: str) -> bool:
    return any(part in NOISE for part in rel.split("/"))


def _fresh(path: Path, since: float) -> bool:
    try:
        return path.lstat().st_mtime >= since - 1
    except OSError:
        return True  # 읽지 못하면 새것으로 본다(놓치는 쪽보다 낫다)


def _added_lines(diff: str) -> str:
    """파일 하나의 diff에서 더해진 줄만. 머리말은 첫 `@@` 앞까지이므로 `+++`처럼 보이는 내용 줄도 놓치지 않는다."""
    out, body = [], False
    for line in diff.splitlines():
        if line.startswith("@@"):
            body = True
        elif body and line.startswith("+"):
            out.append(line[1:])
    return "\n".join(out) + "\n"


def _disk_text(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as f:
            raw = f.read(UNTRACKED_MAX)
    except OSError:
        return None
    return None if b"\0" in raw else raw.decode("utf-8", errors="replace")


def _scan(git: GitFn, workdir: Path, start: str, refs: list[str], since: float) -> list[Finding]:
    root = workdir.resolve()
    found: list[Finding] = []
    # 바뀐 추적 파일: 작업 브랜치 끝, 지금 HEAD, 작업 트리를 각각 시작 커밋과 비교해 합친다
    tracked: set[str] = set(_split(_ok(git(["diff", "--name-only", "-z", *_DIFF, start], workdir), "diff")))
    for ref in refs:
        tracked |= set(_split(_ok(git(["diff", "--name-only", "-z", *_DIFF, start, ref], workdir), "diff")))
    # 변경 숨김 표시(assume-unchanged, skip-worktree)가 걸린 파일은 git diff가 못 본다: 디스크 내용을 시작 커밋과 직접 비교한다
    flagged, hidden_changed = [], set()
    for rec in _split(_ok(git(["ls-files", "-v", "-z"], workdir), "ls-files")):
        tag, rel = rec[0], rec[2:]
        if tag.islower() or tag in "S":
            flagged.append(rel)
            now = git(["hash-object", "--no-filters", "--", rel], workdir)
            then = git(["rev-parse", "-q", "--verify", f"{start}:{rel}"], workdir)
            if now[0] != 0 or then[0] != 0 or now[1].strip() != then[1].strip():
                hidden_changed.add(rel)
    # 새 파일: 무시 규칙에 걸린 것까지(시작 뒤에 생긴 것만), 안에 만든 저장소는 폴더 하나로 나온다
    visible = set(_split(_ok(git(["ls-files", "--others", "--exclude-standard", "-z"], workdir), "ls-files")))
    every = set(_split(_ok(git(["ls-files", "--others", "-z"], workdir), "ls-files")))
    new: set[str] = set()
    nested: list[str] = []
    for rel in sorted(every):
        if _noise(rel) or (rel not in visible and not _fresh(workdir / rel.rstrip("/"), since)):
            continue
        if rel.endswith("/"):
            nested.append(rel)
        else:
            new.add(rel)
    files = sorted(tracked | new | hidden_changed)
    outside = [rel for rel in files if not (workdir / rel).resolve().is_relative_to(root) or (workdir / rel).is_dir()]
    if outside or nested:
        found.append(Finding("stop", "scope", "작업 폴더 밖을 가리키거나 안에 만든 저장소·하위 모듈이라 내용을 확인하지 못했습니다. "
                             f"결과를 받지 않습니다: {_names(outside + nested)}"))
    for code, label, pick, level in (
        ("protected", "보호 항목(승인·안전·인증·설정·예산 코드와 이 검사기) 변경", lambda p: p.startswith(PROTECTED), "warn"),
        ("exec", "실행 지점(저장소 훅·CI·설치·실행 스크립트) 변경", _is_exec, "warn"),
        ("deps", "의존성·잠금 파일 변경: 사용자가 승인하기 전에는 쓰지 마세요", _is_dep, "stop"),
    ):
        hit = [p for p in files if pick(p)]
        if hit:
            found.append(Finding(level, code, f"{label}: {_names(hit)}"))
    hooks = _hooks(workdir)
    if hooks:
        found.append(Finding("warn", "hooks", f"저장소 훅 파일이 있습니다(실행하지 않았습니다): {_names(hooks)}"))
    if flagged:
        found.append(Finding("warn", "hidden", f"변경 숨김 표시(assume-unchanged·skip-worktree)가 걸린 파일: {_names(flagged)}"))
    texts: dict[str, str] = {}
    for rel in files[:MAX_FILES]:
        if rel in new or rel in hidden_changed:
            text = _disk_text(workdir / rel)
            if text is not None:
                texts[rel] = text
        if rel in tracked:
            for ref in ([] if rel in hidden_changed else [None, *refs]):
                args = ["diff", "-U0", *_DIFF, start, *([ref] if ref else []), "--", rel]
                texts[rel] = texts.get(rel, "") + _added_lines(_ok(git(args, workdir), "diff"))
    if len(files) > MAX_FILES:
        found.append(Finding("warn", "many", f"변경 파일이 {len(files)}개라 앞의 {MAX_FILES}개만 비밀·개인 정보를 확인했습니다."))
    leaks = [rel for rel, text in texts.items() if secrets.redact(text) != text]
    personal = [rel for rel, text in texts.items() if _PERSONAL.search(text)]
    if leaks:
        found.append(Finding("warn", "secret", f"비밀 모양의 값이 더해졌습니다(값은 보이지 않음): {_names(leaks)}"))
    if personal:
        found.append(Finding("warn", "personal", f"이메일이나 홈 경로 같은 개인 정보 모양이 더해졌습니다(값은 보이지 않음): {_names(personal)}"))
    added = removed = 0
    for ref in [None, *refs]:
        a = r = 0
        for row in _split(_ok(git(["diff", "--numstat", "-z", *_DIFF, start, *([ref] if ref else [])], workdir), "diff")):
            parts = row.split("\t")
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                a, r = a + int(parts[0]), r + int(parts[1])
        added, removed = max(added, a), max(removed, r)
    found.append(Finding("info", "size", f"변경 {len(files)}개 파일(새 파일 {len(new)}개), 추적 파일 기준 +{added} −{removed}줄. 작업 계약에 숫자 한도가 없어 넘는지는 판정하지 않았습니다."))
    return found


def inspect(workdir: Path, start: str, *, branch: str = "", since: float = 0.0, git: GitFn, capture, env) -> list[Finding]:
    """작업 브랜치의 변경을 읽어 결과 글감을 만든다. 검사가 어떤 이유로든 실패하면 예외 대신 멈춤 결과를 돌려준다.
    `git`은 훅·설정 실행을 끈 git 호출, `capture`·`env`는 설정 파일 검사용, `since`는 실행을 시작한 시각(이전부터 있던 무시 파일을 새것으로 보지 않는다)."""
    try:
        with tempfile.TemporaryDirectory(prefix="ohbuba-gitcfg-") as neutral:
            unsafe = gitconfig_check.problems(workdir, capture, env, cwd=Path(neutral))
        if unsafe:
            return [Finding("stop", "config", "실행 중에 저장소 설정이 허용하지 않는 상태로 바뀌어 git 검사를 하지 않았습니다. 이 브랜치를 쓰지 마세요.")]
        refs: list[str] = []
        if branch:
            tip = git(["rev-parse", "--verify", "-q", f"refs/heads/{branch}^{{commit}}"], workdir)
            if tip[0] != 0:
                return [Finding("stop", "git", "작업 브랜치를 찾지 못해 결과를 확인하지 못했습니다. 이 브랜치를 쓰지 마세요.")]
            refs.append(tip[1].strip())
        head = git(["rev-parse", "--verify", "-q", "HEAD^{commit}"], workdir)
        if head[0] == 0 and head[1].strip() not in refs:
            refs.append(head[1].strip())
        return _scan(git, workdir, start, refs, since)
    except Exception as exc:  # noqa: BLE001 - 시간 초과·인코딩·git 실패 어느 것이든 "확인하지 못함"으로 알린다
        return [Finding("stop", "error", f"결과 확인 중 오류({type(exc).__name__})가 나서 확인하지 못했습니다. 이 브랜치를 쓰지 마세요.")]


def _hooks(workdir: Path) -> list[str]:
    """훅 폴더: `.git`이 폴더이든 연결된 작업 트리(파일)이든 git이 읽는 이 작업 트리의 폴더와 공통 폴더 둘 다."""
    dirs = gitconfig_check.git_dirs(workdir)
    names: list[str] = []
    for base in sorted({d for d in (dirs or ())}) if dirs else []:
        hooks = base / "hooks"
        try:
            if hooks.is_dir():
                names += [p.name for p in hooks.iterdir() if p.is_file() and not p.name.endswith(".sample")]
        except OSError:
            names.append("(훅 폴더를 읽지 못함)")
    return sorted(set(names))


def render(findings: list[Finding]) -> str:
    """도구 출력 앞에 붙일 글. 멈춤 → 경고 → 알림 순."""
    order = {"stop": 0, "warn": 1, "info": 2}
    mark = {"stop": "멈춤", "warn": "경고", "info": "알림"}
    lines = ["[결과 확인: 어부바 코드가 변경을 직접 읽은 것이며 OpenCode의 완료 보고와 무관합니다. 시험·ruff는 돌리지 않았습니다]"]
    lines += [f"- {mark[f.level]}: {f.text}" for f in sorted(findings, key=lambda f: order[f.level])]
    if any(f.level == "stop" for f in findings):
        lines.append("멈춤 항목이 있습니다. 사용자에게 알리고 허락받기 전에는 이 브랜치를 쓰거나 반영하지 마세요.")
    return "\n".join(lines) + "\n"
