"""git 폴더에서 셸 명령이 지우거나 덮어쓰면 되살릴 수 없는 원본 파일(추적 안 함, 커밋 안 한 수정)을 찾고 백업한다.

백업은 기존 세션 백업 저장소(`/백업 복원`)를 그대로 쓴다. 대상을 글자로 알 수 있는 흔한 형태만 잡는다. 스크립트나
인터프리터가 안에서 지우는 것은 명령만 봐서는 알 수 없다. 대상을 알 수 없는 삭제는 "백업하지 못함"으로 돌려 게이트가 묻는다.
"""

from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from ohbuba.gitutil import GitRunner
from ohbuba.safety import shellrisk
from ohbuba.safety.backup import MAX_WALK, BackupStore, _stage_targets, truncating_overwrites

_DELETE = frozenset({"rm", "unlink", "shred", "trash", "del", "erase", "rd", "remove-item", "ri"})
_COPY_MOVE = frozenset({"mv", "cp", "move-item", "copy-item"})
_RUNS_OTHER = frozenset({"sudo", "doas", "xargs", "find", "timeout", "parallel"})  # 뒤에 적힌 명령을 대신 실행한다
_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "eval", "pwsh", "powershell"})
_INTERPRETERS = frozenset({"python", "python3", "node", "ruby", "perl"})
_DELETE_IN_CODE = re.compile(r"rmtree|unlink|os\.remove|rmSync|\brm\b")
_DELETE_WORD = re.compile(r"\b(?:rm|unlink|shred)\b")
_KEYWORDS = frozenset({"then", "do", "else", "elif", "if", "while", "until", "{", "(", "!", "}", ")"})
_CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".ohbuba"})  # 다시 만들어진다
# 작업 복사본에서 도는 명령이 원본을 가리킬 수 있는 모양: 상위 폴더, 홈
_OUTWARD = re.compile(r"""(?:^|[\s=/'"])\.\.(?:$|[\s/'";&|)])|~|\$\{?HOME\b""")

_UNKNOWN_DELETE = "지우는 대상을 명령만 보고 알 수 없어 백업하지 못했습니다."
_UNKNOWN_MOVED = "명령이 작업 폴더를 옮긴 뒤 파일을 지우거나 쓰므로 어느 파일이 바뀔지 정확히 알 수 없어 백업하지 못했습니다."


@dataclass
class Scan:
    files: list[Path] = field(default_factory=list)  # 지워지거나 덮어써질, 지금 있는 파일
    problems: list[str] = field(default_factory=list)  # 대상을 알 수 없는 이유


def scan(command: str, *, cwd: Path, root: Path, copy: Path | None, shell: str, home: str) -> Scan:
    """명령이 바꿀 원본 파일. cwd는 명령이 도는 폴더, copy는 작업 복사본(없으면 None)."""
    found = Scan()
    if copy is not None:  # 작업 복사본 안에서만 도는 명령은 원본을 바꾸지 않는다
        outside = command.replace(str(copy), "")
        if str(root) not in outside and _OUTWARD.search(outside) is None:
            return found
    overwrites = truncating_overwrites(command, cwd, within=root)
    if overwrites.ambiguous:
        found.problems.append(_UNKNOWN_MOVED)
    found.files += overwrites.targets
    _segments(command, found, cwd=cwd, shell=shell, home=home, depth=0)
    real = root.resolve()
    inside = []
    for path in found.files:
        try:
            rel = path.resolve().relative_to(real)
        except (ValueError, OSError):
            continue
        if not _CACHE_DIRS.intersection(rel.parts[:-1]) and path.suffix != ".pyc":
            inside.append(path.resolve())
    found.files = list(dict.fromkeys(inside))
    found.problems = list(dict.fromkeys(found.problems))
    return found


def _segments(command: str, found: Scan, *, cwd: Path, shell: str, home: str, depth: int) -> None:
    if ("$(" in command or "`" in command) and _DELETE_WORD.search(command):
        found.problems.append(_UNKNOWN_DELETE)
    moved = False
    for seg in shellrisk._split(command, shell):
        words = [w for w in shellrisk._resolved(seg, home).words]
        while words and (words[0] in _KEYWORDS or words[0].startswith("(")):
            words = words[1:] if words[0] in _KEYWORDS else [words[0].lstrip("("), *words[1:]]
        i = shellrisk._first_cmd(words)
        if i >= len(words):
            continue
        cmd, args = shellrisk._base(words[i]), words[i + 1:]
        if cmd in ("cd", "pushd", "popd", "set-location"):
            moved = True
        elif cmd in _DELETE:
            _delete(cmd, args, found, cwd=cwd, moved=moved)
        elif cmd in _COPY_MOVE:
            _copy(args, found, cwd=cwd, moved=moved)
        elif cmd in ("sed", "truncate", "dd"):
            for target in _stage_targets(words[i:])[0]:
                found.files += [p for p in _expand(target, found, cwd, moved) if p.is_file()]
        elif cmd == "git" and _destroys(words[i:]):
            found.problems.append(_UNKNOWN_DELETE)
        elif cmd == "rsync" and any(a.startswith("--delete") for a in args):
            found.problems.append(_UNKNOWN_DELETE)
        elif cmd in _RUNS_OTHER and (any(shellrisk._base(a) in _DELETE for a in args) or "-delete" in args):
            found.problems.append(_UNKNOWN_DELETE)
        elif cmd in _SHELLS and depth < 2:
            inner = Scan()
            for script in (a for a in args if " " in a):
                _segments(script, inner, cwd=cwd, shell=shell, home=home, depth=depth + 1)
            if inner.files or inner.problems:
                found.problems.append(_UNKNOWN_DELETE)
        elif cmd in _INTERPRETERS and any(a in ("-c", "-e") for a in args) \
                and any(_DELETE_IN_CODE.search(a) for a in args):
            found.problems.append(_UNKNOWN_DELETE)


def _destroys(words: list[str]) -> bool:
    """커밋 안 한 수정이나 추적 안 하는 파일을 없애는 git 명령."""
    sub, rest = shellrisk._git_sub(words)
    if sub == "restore":
        return not ({"--staged", "-S"} & set(rest)) or bool({"--worktree", "-W"} & set(rest))
    if sub == "checkout":
        return bool({"--", ".", "-f", "--force"} & set(rest))
    if sub == "switch":
        return bool({"-f", "--force", "--discard-changes"} & set(rest))
    if sub == "rm":
        return bool({"-f", "--force"} & set(rest))
    return shellrisk._Assessor._git_destroys(words)


def _expand(target: str, found: Scan, cwd: Path, moved: bool) -> list[Path]:
    """명령에 적힌 대상 하나를 지금 있는 경로로 푼다. 알 수 없으면 문제로 남긴다."""
    target = target.rstrip(")")
    if not target:
        return []
    if any(c in target for c in "$`{}") or "%" in target and os.name == "nt":
        found.problems.append(_UNKNOWN_DELETE)
        return []
    target = os.path.expanduser(target)
    if moved and not os.path.isabs(target):
        found.problems.append(_UNKNOWN_MOVED)
        return []
    if any(c in target for c in "*?["):
        return [cwd / hit for hit in glob.glob(target, root_dir=cwd)]
    path = cwd / target
    return [path] if path.exists() or path.is_symlink() else []


def _walk(folder: Path, found: Scan) -> list[Path]:
    files: list[Path] = []
    count = 0
    for top, dirs, names in os.walk(folder):
        if ".git" in dirs:
            found.problems.append("`.git` 폴더가 든 폴더를 지우거나 옮겨 백업하지 못했습니다.")
            return []
        dirs[:] = [d for d in dirs if d not in _CACHE_DIRS]
        for name in names:
            count += 1
            if count > MAX_WALK:
                found.problems.append(f"파일이 {MAX_WALK}개를 넘어 백업하지 못했습니다.")
                return []
            path = Path(top) / name
            if path.is_file() and not path.is_symlink():
                files.append(path)
    return files


def _operands(args: list[str]) -> tuple[list[str], list[str]]:
    if "--" in args:
        at = args.index("--")
        flags, names = _operands(args[:at])
        return flags, names + args[at + 1:]
    return [a for a in args if a.startswith("-")], [a for a in args if not a.startswith("-")]


def _delete(cmd: str, args: list[str], found: Scan, *, cwd: Path, moved: bool) -> None:
    flags, names = _operands(args)
    recursive = cmd in ("trash", "rd", "remove-item", "ri") or any(
        f == "--recursive" or (not f.startswith("--") and ("r" in f or "R" in f)) for f in flags)
    for name in names:
        for path in _expand(name, found, cwd, moved):
            if path.is_symlink():  # 링크만 지워진다
                continue
            if path.is_file():
                found.files.append(path)
            elif path.is_dir() and recursive:
                found.files += _walk(path, found)


def _copy(args: list[str], found: Scan, *, cwd: Path, moved: bool) -> None:
    """mv·cp가 덮어쓸 도착 파일. 옮겨지는 원본은 새 자리에 남으므로 백업하지 않는다."""
    flags, names = _operands(args)
    if any(f.startswith("--target") or f == "-t" for f in flags):
        found.problems.append(_UNKNOWN_DELETE)
        return
    if len(names) < 2:
        return
    dst = _expand(names[-1], found, cwd, moved)
    if len(dst) != 1:
        return
    for src in (p for name in names[:-1] for p in _expand(name, found, cwd, moved)):
        if src.is_dir():
            base = dst[0] / src.name if dst[0].is_dir() else dst[0]
            targets = [base / f.relative_to(src) for f in _walk(src, found)]
        else:
            targets = [dst[0] / src.name if dst[0].is_dir() else dst[0]]
        found.files += [t for t in targets if t.is_file() and t != src]


def unrecoverable(git: GitRunner, root: Path, files: list[Path]) -> tuple[list[Path], list[str]]:
    """files 가운데 git으로 되살릴 수 없는 것: 추적하지 않거나 마지막 커밋과 다른 파일."""
    lost: list[Path] = []
    for start in range(0, len(files), 100):
        chunk = files[start:start + 100]
        rels = [path.relative_to(root.resolve()).as_posix() for path in chunk]
        specs = [f":(literal){rel}" for rel in rels]
        tracked = git.run(["ls-files", "-z", "--", *specs], root)
        dirty = git.run(["diff", "--name-only", "--relative", "-z", "HEAD", "--", *specs], root)
        if tracked.rc != 0 or dirty.rc != 0:
            return [], [f"`{rels[0]}` 등이 git으로 되살릴 수 있는지 확인하지 못해 백업하지 못했습니다."]
        clean = set(tracked.out.split("\0")) - set(dirty.out.split("\0"))
        lost += [path for path, rel in zip(chunk, rels, strict=True) if rel not in clean]
    return lost, []


def save(store: BackupStore, path: Path) -> tuple[str, str]:
    """지금 내용을 백업한다. (백업한 세션 번호, 못 한 이유). 같은 파일의 다른 내용이 이미 있으면 다음 번호에 담는다."""
    rel = store.rel(path)
    for number in range(1, 100):
        slot = store.numbered(number)
        dest = slot.root / rel
        if dest.is_file():
            if dest.read_bytes() == path.read_bytes():
                return slot.session_id, ""
            continue
        if rel in slot._done:
            continue
        status, why = slot.plan(path)
        if status != "backup":
            return "", why or f"`{rel}`을(를) 백업하지 못했습니다."
        slot.prepare(path)
        return slot.session_id, ""
    return "", f"`{rel}`의 백업이 너무 많아 더 담지 못했습니다."
