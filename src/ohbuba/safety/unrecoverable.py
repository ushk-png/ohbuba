"""git 폴더에서 셸 명령이 지우거나 덮어쓰면 되살릴 수 없는 원본 파일(추적 안 함, 커밋 안 한 수정)을 찾고 백업한다.

백업은 기존 세션 백업 저장소(`/백업 복원`)를 그대로 쓴다. 대상을 글자로 알 수 있는 흔한 형태만 잡는다. 스크립트나
인터프리터가 안에서 지우는 것은 명령만 봐서는 알 수 없다. 대상을 알 수 없는 삭제는 "백업하지 못함"으로 돌려 게이트가 묻는다.
작업 파일을 버리는 git 명령(reset --hard, restore, checkout, switch -f, rm -f, clean)은 사라질 파일을 git으로 구한다.
stash·브랜치 삭제처럼 파일 백업으로 되살릴 수 없는 git 명령은 여기서 다루지 않는다.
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
_CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})  # 다시 만들어진다
INSTALL_DIRS = frozenset({"node_modules", ".venv", "venv"})  # git이 추적하는 파일이 없으면 백업하지 않는다(다시 설치)
# 앞에 있어도 git 명령이 버릴 파일 목록을 바꾸지 않는 명령
_HARMLESS = frozenset({"ls", "cat", "echo", "printf", "pwd", "true", "head", "tail", "wc"})
_GIT_HARMLESS = frozenset({"status", "diff", "log", "show", "rev-parse", "ls-files", "blame", "describe"})
_UNKNOWN_GIT = "git 명령이 버릴 파일을 정확히 알 수 없어 백업하지 못했습니다."
# 작업 복사본에서 도는 명령이 원본을 가리킬 수 있는 모양: 상위 폴더, 홈
_OUTWARD = re.compile(r"""(?:^|[\s=/'"])\.\.(?:$|[\s/'";&|)])|~|\$\{?HOME\b""")

_UNKNOWN_DELETE = "지우는 대상을 명령만 보고 알 수 없어 백업하지 못했습니다."
_UNKNOWN_MOVED = "명령이 작업 폴더를 옮긴 뒤 파일을 지우거나 쓰므로 어느 파일이 바뀔지 정확히 알 수 없어 백업하지 못했습니다."


@dataclass
class Scan:
    files: list[Path] = field(default_factory=list)  # 지워지거나 덮어써질, 지금 있는 파일
    problems: list[str] = field(default_factory=list)  # 대상을 알 수 없는 이유
    installs: list[str] = field(default_factory=list)  # 백업하지 않고 지우는 설치 폴더(작업 폴더 기준)
    git: GitRunner | None = None
    root: Path = Path()
    changed: bool = False  # 앞 조각이 파일이나 저장소를 바꿀 수 있다(뒤의 git 명령이 버릴 목록을 미리 알 수 없다)


def scan(command: str, *, cwd: Path, root: Path, copy: Path | None, shell: str, home: str, git: GitRunner) -> Scan:
    """명령이 바꿀 원본 파일. cwd는 명령이 도는 폴더, copy는 작업 복사본(없으면 None)."""
    found = Scan(git=git, root=root.resolve())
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
        if not _CACHE_DIRS.intersection(rel.parts[:-1]) and path.suffix != ".pyc" and not _in_worktrees(rel):
            inside.append(path.resolve())
    found.files = list(dict.fromkeys(inside))
    found.problems = list(dict.fromkeys(found.problems))
    found.installs = list(dict.fromkeys(found.installs))
    return found


def _in_worktrees(rel: Path) -> bool:
    return (".ohbuba", "worktrees") in zip(rel.parts, rel.parts[1:], strict=False)


def _install_dir(path: Path, found: Scan) -> bool:
    """백업 없이 지워도 되는 설치 폴더인가. 맞으면 적어 둔다. 링크나 작업 폴더 밖, 추적 파일이 있으면 아니다."""
    if path.name not in INSTALL_DIRS or path.is_symlink() or not path.is_dir():
        return False
    try:
        rel = path.resolve().relative_to(found.root).as_posix()
    except (ValueError, OSError):
        return False
    tracked = found.git.run(["ls-files", "-z", "--", f":(literal){rel}"], found.root)
    if tracked.rc != 0 or tracked.out:
        return False
    found.installs.append(rel)
    return True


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
        harmless = not seg.redirects and (cmd in _HARMLESS or cmd in ("cd", "pushd", "popd") or (
            cmd == "git" and shellrisk._git_sub(words[i:])[0] in _GIT_HARMLESS))
        if cmd in ("cd", "pushd", "popd", "set-location"):
            moved = True
        elif cmd in _DELETE:
            _delete(cmd, args, found, cwd=cwd, moved=moved)
        elif cmd in _COPY_MOVE:
            _copy(args, found, cwd=cwd, moved=moved)
        elif cmd in ("sed", "truncate", "dd"):
            for target in _stage_targets(words[i:])[0]:
                found.files += [p for p in _expand(target, found, cwd, moved) if p.is_file()]
        elif cmd == "git":
            if _git(words, i, found, cwd=cwd, moved=moved):
                continue  # 버릴 목록을 바꾸지 않았다
        elif cmd == "rsync" and any(a.startswith("--delete") for a in args):
            found.problems.append(_UNKNOWN_DELETE)
        elif cmd in _RUNS_OTHER and (any(shellrisk._base(a) in _DELETE for a in args) or "-delete" in args):
            found.problems.append(_UNKNOWN_DELETE)
        elif cmd in _SHELLS and depth < 2:
            inner = Scan(git=found.git, root=found.root)
            for script in (a for a in args if " " in a):
                _segments(script, inner, cwd=cwd, shell=shell, home=home, depth=depth + 1)
            if inner.files or inner.problems or inner.installs:
                found.problems.append(_UNKNOWN_DELETE)
        elif cmd in _INTERPRETERS and any(a in ("-c", "-e") for a in args) \
                and any(_DELETE_IN_CODE.search(a) for a in args):
            found.problems.append(_UNKNOWN_DELETE)
        if not harmless:
            found.changed = True


def _git(words: list[str], start: int, found: Scan, *, cwd: Path, moved: bool) -> bool:
    """작업 파일을 버리는 git 명령이 버릴 파일을 찾는다. 뒤의 git 명령이 볼 상태를 바꾸지 않으면 True."""
    sub, rest = shellrisk._git_sub(words[start:])
    if sub not in ("reset", "restore", "checkout", "switch", "rm", "clean"):
        return sub in _GIT_HARMLESS
    flags, names = _operands(rest)
    short = "".join(f[1:] for f in flags if not f.startswith("--"))
    if sub == "reset" and "--hard" not in flags:
        return False
    if sub == "clean" and ("n" in short or "--dry-run" in flags):
        return True
    if sub == "restore" and _staged(flags) and not ("--worktree" in flags or "W" in short):
        return False
    if sub == "rm" and ("--cached" in flags or not _forced(flags)):
        return False
    if sub in ("switch", "checkout") and not _forced(flags) \
            and (sub == "switch" or (not names and "." not in rest)):
        return False  # 강제가 아니면 git이 커밋 안 한 수정을 버리지 않는다
    options = words[start + 1:len(words) - len(rest) - 1]  # git과 하위 명령 사이의 전역 옵션
    where = cwd
    while len(options) >= 2 and options[0] == "-C":
        where, options = where / os.path.expanduser(options[1]), options[2:]
    unclear = moved or found.changed or any(o != "--no-pager" for o in options) \
        or any(w.startswith("GIT_") for w in words[:start]) or any(c in w for w in words[start:] for c in "$`{") \
        or any(f.startswith("--pathspec-from-file") for f in flags)
    if unclear:
        found.problems.append(_UNKNOWN_GIT)
        return False
    try:
        rel = where.resolve().relative_to(found.root)
    except (ValueError, OSError):
        return False  # 원본 작업 폴더 밖의 저장소
    if _in_worktrees(rel):
        return False
    if sub == "clean":
        _clean(rest, found, where)
        return False
    return _discard(sub, rest, found, where)


def _forced(flags: list[str]) -> bool:
    return any(f in ("--force", "--discard-changes") or (not f.startswith("--") and "f" in f) for f in flags)


def _staged(flags: list[str]) -> bool:
    return any(f == "--staged" or (not f.startswith("--") and "S" in f) for f in flags)


def _clean(rest: list[str], found: Scan, where: Path) -> None:
    """같은 옵션의 `git clean -n` 결과가 사라질 대상이다(-x·-X 포함)."""
    kept: list[str] = []
    forces = 0
    for arg in rest:
        if arg == "--force":
            forces += 1
        elif arg.startswith("-") and not arg.startswith("--") and arg != "-":
            head, sep, value = arg[1:].partition("e")  # -e 뒤는 무늬
            forces += head.count("f")
            if "i" in head:
                found.problems.append(_UNKNOWN_GIT)
                return
            head = head.replace("f", "").replace("q", "")
            if head or sep:
                kept.append("-" + head + sep + value)
        elif arg != "--quiet":
            kept.append(arg)
    listed = found.git.run(["clean", "-n", *kept], where, c_locale=True)
    if listed.rc != 0 or forces > 1:  # -ff는 안에 든 다른 저장소까지 지운다
        found.problems.append(_UNKNOWN_GIT)
        return
    for line in listed.out.splitlines():
        if line.startswith("Would skip repository "):
            continue
        name = line.removeprefix("Would remove ")
        if name == line or name.startswith('"'):
            found.problems.append(_UNKNOWN_GIT)
            return
        _lose(where / name, found)


def _lose(path: Path, found: Scan) -> None:
    """git이 지우거나 덮어쓸 경로 하나(폴더면 안의 파일)."""
    if path.is_symlink():
        return
    if path.is_dir():
        if not _install_dir(path, found) and not (path / ".git").exists():
            found.files += _walk(path, found)
    elif path.is_file():
        found.files.append(path)
    else:  # 그 자리의 상위가 파일이면 폴더로 바뀌며 지워진다
        found.files += [p for p in path.parents if p.is_file()]


def _discard(sub: str, rest: list[str], found: Scan, where: Path) -> bool:
    """reset --hard, restore, checkout, switch, rm -f가 버릴 파일. 뒤의 git 명령이 볼 상태를 바꾸지 않으면 True."""
    git = found.git

    def commit(name: str) -> bool:
        return git.run(["rev-parse", "--verify", "-q", "--end-of-options", f"{name}^{{commit}}"], where).rc == 0

    source: str | None = None  # 내용을 가져올 커밋(None이면 색인)
    values = {"-s", "--source", "-b", "-B", "-c", "-C", "--orphan", "--conflict"}
    flags: list[str] = []
    before: list[str] = []
    after: list[str] | None = None
    i = 0
    while i < len(rest):
        arg = rest[i]
        if after is not None:
            after.append(arg)
        elif arg == "--":
            after = []
        elif arg in values and not (arg in ("-s", "-c", "-C") and sub in ("reset", "rm")):
            flags.append(arg)
            if arg in ("-s", "--source"):
                source = rest[i + 1] if i + 1 < len(rest) else ""
            i += 1
        elif arg.startswith("--source="):
            source = arg.split("=", 1)[1]
        elif arg.startswith("-s") and sub == "restore" and len(arg) > 2:
            source = arg[2:]
        elif arg.startswith("-") and len(arg) > 1:
            flags.append(arg)
        else:
            before.append(arg)
        i += 1
    forced = _forced(flags)
    paths: list[str] = []
    if "--orphan" in flags:
        found.problems.append(_UNKNOWN_GIT)
        return False
    if sub == "reset":
        if len(before) > 1 or after:
            found.problems.append(_UNKNOWN_GIT)
            return False
        source = before[0] if before else "HEAD"
    elif sub in ("restore", "rm"):
        paths = before + (after or [])
        if sub == "restore" and source is None and _staged(flags):
            source = "HEAD"
        if not paths:
            return True
    elif sub == "switch":
        source = before[0] if before else "HEAD"
    else:  # checkout
        if after is not None:
            paths, source = after, before[0] if before else None
        elif before and commit(before[0]):
            paths, source = before[1:], before[0]
        elif before:
            if forced and not git.run(["ls-files", "--", *before], where).out:
                found.problems.append(_UNKNOWN_GIT)  # 원격 브랜치 이름처럼 대상을 알 수 없음
                return False
            paths = before
        else:
            source = "HEAD"
        if not paths and not forced:
            return False
    if source is not None and not commit(source):
        found.problems.append(_UNKNOWN_GIT)
        return False
    top = git.run(["rev-parse", "--show-toplevel"], where)

    def names(*args: str) -> set[str] | None:
        done = git.run(["diff", "--name-only", "--no-renames", "-z", *args, "--", *paths], where)
        return None if done.rc != 0 else {p for p in done.out.split("\0") if p}

    dirty = names("HEAD")
    other = names("HEAD", source) if source not in (None, "HEAD") else set()
    staged, unstaged = names("--cached", "HEAD"), names()
    if top.rc != 0 or dirty is None or other is None or staged is None or unstaged is None:
        found.problems.append(_UNKNOWN_GIT)
        return False
    if (source is not None or sub == "rm") and staged & unstaged:  # 색인에만 있는 내용은 파일이 아니라 담을 수 없다
        found.problems.append("색인에 따로 올려 둔 내용이 있어 모두 백업하지 못합니다.")
    lost = dirty | other
    base = Path(top.out.strip()).resolve()
    for name in sorted(lost):
        path = base / name
        if not path.resolve().is_relative_to(found.root) and path.exists():
            found.problems.append("작업 폴더 밖의 저장소 파일도 버려져 백업하지 못합니다.")
        _lose(path, found)
    # 다른 커밋으로 옮기거나 .gitignore가 되돌아가면 뒤의 clean이 지울 목록이 달라진다
    return source in (None, "HEAD") and not any(Path(n).name == ".gitignore" for n in lost)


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
        here = Path(top)
        dirs[:] = [d for d in dirs if d not in _CACHE_DIRS and not (d == "worktrees" and here.name == ".ohbuba")
                   and not _install_dir(here / d, found)]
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
            if path.is_symlink():
                if name.endswith("/"):  # `링크/`는 링크가 가리키는 폴더의 내용을 지울 수 있다
                    found.problems.append(_UNKNOWN_DELETE)
                continue  # 링크만 지워진다
            if path.is_file():
                found.files.append(path)
            elif path.is_dir() and recursive and not _install_dir(path, found):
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
