"""파일 백업으로 되살릴 수 없는 git 명령을 찾는다.

- 원격이나 git 기록을 지우는 것(강제 push, 원격 삭제, reflog expire, gc --prune=now, update-ref -d, filter-branch):
  자동이 아니면 카드, 자동은 하지 않는다. 해석하지 못하는 모양도 이쪽으로 둔다.
- 참조만 지우는 것(branch -D, tag -d, stash drop·clear): 지우기 전에 커밋 번호를 적어 복구 명령을 알린다.
  적을 수 없으면 위와 같이 묻는다.

명령 문자열 검사라 보안선이 아니다. git 별칭, 스크립트 안의 git 명령, git 설정이 시키는 강제 push는 잡지 못한다.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from ohbuba.gitutil import GitRunner
from ohbuba.safety import shellrisk
from ohbuba.safety.unrecoverable import _KEYWORDS, _RUNS_OTHER, _SHELLS

_SUBST = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
_READ_SUBS = frozenset({"status", "log", "diff", "show", "rev-parse", "ls-files"})
_READ_CMDS = frozenset({"ls", "cat", "echo", "pwd", "true", "head", "tail", "wc"})
_PUSH_LONG = ("--force", "--force-with-lease", "--delete", "--mirror", "--prune")
_UNREAD = "git 명령의 대상을 해석하지 못했습니다."
_UNKNOWN = "git 명령에 변수나 펼침이 있어 강제·삭제인지 알 수 없습니다."
_QUOTED = re.compile(r"""'([^']*)'|"((?:\\.|[^"\\])*)"|\\(.)""", re.S)
_WHICH_GIT = re.compile(r"""\$\(\s*(?:which|command\s+-v)\s+git\s*\)|`\s*(?:which|command\s+-v)\s+git\s*`""")
_PUSHES = (shellrisk.GIT_PUSH, "send-pack")
# 뒤에 적힌 글을 명령으로 돌리지 않는 것. git 자체는 아래의 하위 명령 판정이 본다
_NEVER_RUNS = frozenset({"git", "gh", "grep", "egrep", "fgrep", "rg", "cat", "ls", "head", "tail", "wc", "man", "which",
                         "type", "sed", "awk"})
_EXPANDS = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}|[*?]|\[[^\]]+\]")  # 따옴표 밖의 중괄호 펼침·글롭


@dataclass
class GitLoss:
    ask: list[str] = field(default_factory=list)  # 카드(자동은 거부)로 보낼 이유
    restores: list[tuple[str, str]] = field(default_factory=list)  # (지우는 것, 복구 명령)
    only_refs: bool = False  # 커밋 번호를 적은 참조 삭제와 읽기 명령뿐이다(카드 없이 실행해도 된다)


def inspect(command: str, *, cwd: Path, shell: str, home: str, git: GitRunner, _depth: int = 0) -> GitLoss:
    found = GitLoss(only_refs=True)  # 아래에서 좁힌다. 참조 삭제가 없으면 마지막에 False
    if _depth < 2:
        for match in _SUBST.finditer(command):
            inner = inspect(match.group(1) or match.group(2) or "", cwd=cwd, shell=shell, home=home, git=git,
                            _depth=_depth + 1)
            if inner.ask or inner.restores:
                found.ask.append(_UNREAD)
    command = _WHICH_GIT.sub("git", command)
    where: Path | None = cwd
    refs_moved = False  # 앞 조각이 브랜치·태그·stash를 바꿀 수 있다(지금 읽은 번호가 지울 때의 번호가 아닐 수 있다)
    stashes = 0
    grouped = "(" in command or "{ " in command
    segs = shellrisk._split(command, shell)
    bare = shellrisk._split(_mask(command), shell)  # 같은 조각·단어에서 따옴표 안만 가린 것
    found.ask += _wrapped_push(segs)
    for at_seg, seg in enumerate(segs):
        words = list(shellrisk._resolved(seg, home).words)
        total = len(words)
        while words and (words[0] in _KEYWORDS or words[0].startswith("(")):
            words = words[1:] if words[0] in _KEYWORDS else [words[0].lstrip("("), *words[1:]]
        masked = bare[at_seg].words[total - len(words):] if len(bare) == len(segs) else words
        if words:
            words[-1] = words[-1].rstrip(")") or words[-1]
        start = shellrisk._first_cmd(words)
        if start >= len(words):
            continue
        cmd, args = shellrisk._base(words[start]), words[start + 1:]
        if "git" in words[start] and _EXPANDS.search(masked[start]):
            found.ask.append(_UNKNOWN)
            continue
        wrapped = False
        if cmd in _RUNS_OTHER:
            at = next((i for i, a in enumerate(args) if shellrisk._base(a) == "git"), None)
            if at is not None:
                cmd, args, wrapped, start = "git", args[at + 1:], True, start + 1 + at
        if cmd in ("cd", "pushd", "popd", "set-location"):
            target = os.path.expanduser(args[0]) if len(args) == 1 else ""
            ok = cmd == "cd" and target and "$" not in target and not grouped and where is not None
            where = where / target if ok and (where / target).is_dir() else None
            continue
        if cmd in _SHELLS:
            for script in (a for a in args if " " in a):
                if _depth < 2:
                    inner = inspect(script, cwd=where or cwd, shell=shell, home=home, git=git, _depth=_depth + 1)
                    if inner.ask or inner.restores:
                        found.ask.append(_UNREAD)
            found.only_refs = False
            continue
        if cmd != "git":
            found.only_refs &= cmd in _READ_CMDS and not seg.redirects
            refs_moved |= cmd not in _READ_CMDS
            continue
        sub, rest = shellrisk._git_sub(["git", *args])
        if _unknown(sub, rest, args, masked[start + 1:]):
            found.ask.append(_UNKNOWN)
            continue
        if sub is None:
            continue
        options = args[:len(args) - len(rest) - 1]
        config = [b for a, b in zip(options, options[1:], strict=False) if a == "-c"]
        if any(c.lower().startswith("alias.") for c in config) \
                or (sub == shellrisk.GIT_PUSH and any(c.lower().startswith("remote.") for c in config)):
            found.ask.append(_UNREAD)
            continue
        flags = [a for a in rest if a.startswith("-") and len(a) > 1]
        short = "".join(f[1:] for f in flags if not f.startswith("--"))
        names = [a for a in rest if not a.startswith("-")]
        why = _destroys_history(sub, rest, flags, short, names)
        if why:
            found.ask.append(why)
            continue
        kind = _ref_delete(sub, flags, short, names)
        if not kind:
            found.only_refs &= sub in _READ_SUBS and not seg.redirects
            moves = sub in ("checkout", "switch") and bool({"-B", "-C", "-f", "--force"} & set(flags))
            moves |= sub == "fetch" and any(":" in n for n in names[1:])
            refs_moved |= moves or sub not in _READ_SUBS | {"checkout", "switch", "fetch", "remote"}
            continue
        found.only_refs &= not wrapped and not seg.redirects
        stashes += kind == "stash"
        folder = _folder(where, options)
        unread = wrapped or refs_moved or stashes > 1 or folder is None \
            or any(w.startswith("GIT_") for w in words[:start]) \
            or any(c in n for n in names for c in ("$`*?[" if kind == "stash" else "$`*?[{"))
        restores = None if unread else _record(git, folder, cwd, kind, flags, short, names)
        if restores is None:
            found.ask.append("지우기 전에 커밋 번호를 적지 못해 복구 명령을 만들 수 없습니다.")
        else:
            found.restores += restores
    found.ask = list(dict.fromkeys(found.ask))
    found.only_refs &= bool(found.restores) and not found.ask
    return found


def _wrapped_push(segs: list) -> list[str]:
    """다른 명령이 감싼 `git push`·`send-pack`(`nice -n 5 git push -f`, `echo '…' | sh`). 앞에 무엇이 있든
    git, push, 강제·삭제 옵션이 차례로 있으면 직접 적은 것과 같게 본다."""
    commands = []
    for seg in segs:
        words = list(seg.words)
        while words and words[0] in _KEYWORDS:
            words = words[1:]
        start = shellrisk._first_cmd(words)
        commands.append((shellrisk._base(words[start].lstrip("(")) if start < len(words) else "", words))
    feeds_shell = any(cmd in _SHELLS or cmd == "source" for cmd, _ in commands)
    found = []
    for cmd, words in commands:
        if cmd in _NEVER_RUNS or (cmd in ("echo", "printf") and not feeds_shell):
            continue  # 글을 출력하거나 찾기만 한다
        tokens = [t for w in words for t in (p.strip("'\"`(){};") for p in w.split()) if t]
        at = next((i for i, t in enumerate(tokens) if shellrisk._base(t) == "git"), None)
        push = None if at is None else next((i for i in range(at + 1, len(tokens)) if tokens[i] in _PUSHES), None)
        if push is None:
            continue
        rest = tokens[push + 1:]
        flags = [a for a in rest if a.startswith("-") and len(a) > 1]
        short = "".join(f[1:] for f in flags if not f.startswith("--"))
        why = _destroys_history(tokens[push], rest, flags, short, [a for a in rest if not a.startswith("-")])
        if why:
            found.append(why)
        elif any(c in a for a in rest for c in "$`"):
            found.append(_UNKNOWN)
    return found


def _mask(command: str) -> str:
    """따옴표 안과 `\\`로 푼 글자를 `q`로 바꾼다. 조각과 단어의 수는 그대로다."""
    def hide(m: re.Match[str]) -> str:
        if m.group(3) is not None:
            return "\\q"
        quote = m.group(0)[0]
        return quote + "q" * (len(m.group(0)) - 2) + quote
    return _QUOTED.sub(hide, command)


def _unknown(sub: str | None, rest: list[str], args: list[str], masked: list[str]) -> bool:
    """펼친 뒤에야 하위 명령이나 옵션이 정해진다(`git push origin {+main,}`, `git branch -{D,D} x`)."""
    at = len(args) - len(rest) - 1 if sub is not None else len(args)  # 하위 명령의 위치
    head, tail = masked[:at + 1], masked[at + 1:]
    if any(_EXPANDS.search(w) for w in head) or (sub is not None and any(c in sub for c in "$`")):
        return True
    if sub in _PUSHES:
        return any(c in a for a in rest for c in "$`") or any(_EXPANDS.search(w) for w in tail)
    if sub == "stash":
        tail = tail[:1]  # `stash push -- *.py`의 파일 글롭은 지우기가 아니다
    return sub in ("branch", "tag", "stash", "reflog", "gc", "update-ref") and any(_EXPANDS.search(w) for w in tail)


def _long(flags: list[str], *full: str) -> bool:
    """git은 긴 옵션을 앞부분만 적어도 받는다(`--del`)."""
    return any(f.startswith("--") and len(f) > 3 and any(o.startswith(f.split("=", 1)[0]) for o in full)
               for f in flags)


def _destroys_history(sub: str, rest: list[str], flags: list[str], short: str, names: list[str]) -> str:
    if sub in _PUSHES:
        if "f" in short or "d" in short or _long(flags, *_PUSH_LONG) \
                or any(n.startswith("+") or (n.startswith(":") and len(n) > 1) for n in names):
            return "원격의 커밋이나 브랜치를 지우거나 덮어쓰는 push입니다."
    elif sub == "reflog" and names[:1] and names[0] in ("expire", "delete"):
        return "reflog를 지워 옛 커밋을 되찾을 수 없게 됩니다."
    elif sub == "gc" and any(f.startswith("--pru") and f.split("=", 1)[-1] in ("now", "all") for f in flags):
        return "가리키는 것이 없는 커밋을 바로 지웁니다."
    elif sub == "update-ref" and ("d" in short or "--stdin" in flags):
        return "참조를 직접 지웁니다."
    elif sub in ("filter-branch", "filter-repo"):
        return "커밋 기록을 통째로 다시 씁니다."
    return ""


def _ref_delete(sub: str, flags: list[str], short: str, names: list[str]) -> str:
    deletes = "d" in short or _long(flags, "--delete")
    remote = "r" in short or _long(flags, "--remotes")  # 원격 추적 가지는 병합 여부를 보지 않고 지운다
    if sub == "branch" and ("D" in short or (deletes and ("f" in short or remote or _long(flags, "--force")))):
        return "branch"
    if sub == "tag" and deletes:
        return "tag"
    if sub == "stash" and names[:1] and names[0] in ("drop", "clear"):
        return "stash"
    return ""


def _folder(where: Path | None, options: list[str]) -> Path | None:
    """git이 실제로 도는 폴더. 알 수 없으면 None."""
    i = 0
    while where is not None and i < len(options):
        if options[i] == "-C" and i + 1 < len(options) and "$" not in options[i + 1]:
            where = where / os.path.expanduser(options[i + 1])
            i += 2
        elif options[i] == "--no-pager":
            i += 1
        else:
            return None
    return where if where is not None and where.is_dir() else None


def _record(git: GitRunner, folder: Path, cwd: Path, kind: str, flags: list[str], short: str,
            names: list[str]) -> list[tuple[str, str]] | None:
    """지울 것의 지금 커밋 번호로 만든 복구 명령. 하나라도 읽지 못하면 None."""
    def read(ref: str) -> str:
        done = git.run(["rev-parse", "--verify", "-q", "--end-of-options", ref], folder)
        return done.out.strip() if done.rc == 0 else ""

    # 다른 저장소면 그 폴더를 명령에 적는다(작업 복사본과 원본은 참조를 함께 쓴다)
    def common(path: Path) -> str:
        done = git.run(["rev-parse", "--git-common-dir"], path)
        return str((path / done.out.strip()).resolve()) if done.rc == 0 else ""

    if not common(folder):
        return None
    prefix = "git" if common(folder) == common(cwd) else f"git -C {shlex.quote(str(folder.resolve()))}"
    if kind == "stash":
        if names[0] == "clear":
            done = git.run(["stash", "list", "--no-show-signature", "--format=%H"], folder)
            shas = done.out.split() if done.rc == 0 else []
            labels = [(f"stash@{{{i}}}", sha) for i, sha in enumerate(shas)][::-1]  # 적은 순서대로 되살리면 순서가 같다
        else:
            raw = names[1] if len(names) > 1 else "0"
            label = f"stash@{{{raw}}}" if raw.isdigit() else raw
            labels = [(label, read(label))] if label.startswith("stash@{") else []
        if not labels or not all(sha for _, sha in labels):
            return None
        return [(label, f"{prefix} stash store -m 복구 {sha}") for label, sha in labels]
    remote = kind == "branch" and ("r" in short or _long(flags, "--remotes"))
    space = "refs/tags/" if kind == "tag" else "refs/remotes/" if remote else "refs/heads/"
    out = []
    for name in names:
        sha = read(space + name)
        if not sha:
            return None
        quoted = shlex.quote(name)
        how = f"tag {quoted}" if kind == "tag" else f"update-ref {shlex.quote(space + name)}" if remote \
            else f"branch {quoted}"
        out.append((name, f"{prefix} {how} {sha}"))
    return out or None
