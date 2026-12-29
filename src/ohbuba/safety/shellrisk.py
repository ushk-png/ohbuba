"""위험한 셸 명령 판정. 명령 문자열로 판단하므로 오탐과 미탐이 있을 수 있다(경고라서 확인 한 번으로 넘어간다).

대상: 작업 공간 밖 삭제·덮어쓰기, 외부로 데이터 보내기, 민감한 경로 읽기, 관리자 권한,
프로세스 종료, 서비스 재시작, 전역 패키지 설치, 커밋 작성자 변경. 읽기 전용 명령은 경고하지 않는다.
운영체제에 상관없이 같은 문자열 처리를 하며 bash/zsh와 PowerShell을 모두 이해한다.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from ohbuba.safety.paths import inside, is_absolute_like, is_sensitive_path, resolve_home

LABELS = {
    "delete_outside": "작업 공간 밖 삭제",
    "overwrite_outside": "작업 공간 밖 덮어쓰기·쓰기",
    "exfil": "외부로 데이터 보내기",
    "sensitive_read": "민감한 경로 접근",
    "admin": "관리자 권한",
    "process_kill": "프로세스 종료",
    "restart": "서비스·시스템 재시작/변경",
    "global_install": "전역 패키지 설치",
    "git_identity": "커밋 작성자 변경 시도",
    "scan_outside": "작업 공간 밖 재귀 탐색",
    "delete": "삭제 명령",
    # 아래는 unvetted()가 카드에 이유로 붙인다(위험을 찾았다는 뜻이 아니라 안전 목록 밖이라 확인한다는 뜻)
    "inline_code": "해석기로 코드 바로 실행(-c/-e)",
    "pipe_shell": "다른 명령의 출력을 셸·해석기로 실행",
    "eval": "문자열이나 파일을 명령으로 실행(eval·exec·source)",
    "package_install": "패키지 설치(설치 스크립트가 실행될 수 있음)",
    "schedule": "예약 실행·서비스 등록 변경",
    "unvetted": "안전 목록에 없는 명령",
}


# 고위험 분류: 원격 채널(Telegram, 원격 웹)에서는 기본으로 승인할 수 없다(삭제, 재시작, 관리자 권한,
# 전역 설치, 커밋 작성자 변경). 나머지는 경고 수준이다.
HIGH_RISK_CATEGORIES = frozenset({"delete", "delete_outside", "overwrite_outside", "admin", "restart", "global_install",
                                  "git_identity", "process_kill"})


@dataclass(frozen=True)
class Risk:
    category: str
    detail: str  # 문제가 된 명령 조각
    reads: tuple[str, ...] = field(default=(), compare=False)  # sensitive_read: 이 조각이 읽는 민감한 낱말

    @property
    def label(self) -> str:
        return LABELS[self.category]


@dataclass
class _Segment:
    words: list[str]
    redirects: list[tuple[str, str]]  # (연산자, 대상)
    raw: str
    piped: bool = False  # 앞 조각의 출력을 `|`로 받는다


_OPS = {";", "|", "||", "&&", "&"}


def _split(command: str, shell: str) -> list[_Segment]:
    """따옴표를 지키며 `; | && ||`와 줄바꿈으로 조각을 나누고 리다이렉션을 따로 뽑는다."""
    ps = shell == "powershell"
    segs: list[_Segment] = []
    words: list[str] = []
    redirs: list[tuple[str, str]] = []
    cur: list[str] = []
    started = False  # 빈 따옴표("")도 단어로 센다
    pending_redirect: str | None = None
    seg_start = 0
    piped = False  # 지금 조각이 `|` 뒤에 왔는가
    i, n = 0, len(command)

    def push_word() -> None:
        nonlocal cur, started, pending_redirect
        if started or cur:
            text = "".join(cur)
            if pending_redirect is not None:
                redirs.append((pending_redirect, text))
                pending_redirect = None
            else:
                words.append(text)
        cur, started = [], False

    def end_segment(at: int, *, pipe: bool = False) -> None:
        nonlocal words, redirs, seg_start, piped
        push_word()
        if words or redirs:
            segs.append(_Segment(words, redirs, command[seg_start:at].strip(), piped))
        words, redirs = [], []
        seg_start = at + 1
        piped = pipe

    while i < n:
        ch = command[i]
        if ch == "'":
            started = True
            j = i + 1
            while j < n and command[j] != "'":
                j += 1
            cur.append(command[i + 1:j])
            i = j + 1
            continue
        if ch == '"':
            started = True
            j = i + 1
            while j < n and command[j] != '"':
                if command[j] == ("`" if ps else "\\") and j + 1 < n:
                    j += 1
                cur.append(command[j])
                j += 1
            i = j + 1
            continue
        if ch == ("`" if ps else "\\") and i + 1 < n:
            cur.append(command[i + 1])
            started = True
            i += 2
            continue
        if ch in " \t\r":
            push_word()
            i += 1
            continue
        if ch in "\n;":
            end_segment(i)
            i += 1
            continue
        if ch in "|&":
            two = command[i:i + 2]
            if ch == "&" and not ps and two == "&>":  # &> 파일
                push_word()
                pending_redirect = "&>"
                i += 2
                continue
            stderr_pipe = not ps and two == "|&"  # `a |& b`: 오류 출력까지 b로 넘기는 파이프
            end_segment(i, pipe=ch == "|" and two != "||")
            if stderr_pipe:
                seg_start = i + 2  # 다음 조각 글에 `&`가 섞이지 않게
            i += 2 if two in ("||", "&&") or stderr_pipe else 1
            continue
        if ch in "<>":
            # `2>&1`, `>&2`처럼 파일이 아닌 리다이렉션은 건너뛴다
            digits = "".join(cur)
            if digits.isdigit():  # 2> 같은 파일 번호
                cur, started = [], False
            else:
                push_word()
            j = i
            while j < n and command[j] == ch:
                j += 1
            if j < n and command[j] == "&":  # >&1
                j += 1
                while j < n and command[j].isdigit():
                    j += 1
                i = j
                continue
            if ch == ">":
                pending_redirect = command[i:j]
            i = j
            continue
        cur.append(ch)
        started = True
        i += 1
    end_segment(n)
    return segs


_PREFIX_WRAPPERS = {"env", "command", "builtin", "nohup", "time", "exec", "nice", "stdbuf", "setsid", "caffeinate"}
_ASSIGN_WORD = re.compile(r"^(?:\$env:)?[A-Za-z_][A-Za-z0-9_]*=")

_ADMIN = {"sudo", "su", "doas", "runas", "gsudo", "pkexec"}
_KILL = {"kill", "pkill", "killall", "taskkill", "stop-process", "spps", "xkill"}
_SEARCH_CMDS = {"grep", "egrep", "fgrep", "rg", "ag", "ack"}  # 첫 인자가 찾을 낱말인 명령
_DELETE = {"rm", "rmdir", "unlink", "shred", "del", "erase", "rd", "remove-item", "ri", "trash"}
_COPYMOVE = {"cp", "mv", "install", "copy", "copy-item", "cpi", "move", "move-item", "mi", "ln", "rename-item", "ren", "rni"}
_WRITERS = {"tee", "set-content", "add-content", "out-file", "new-item", "ni", "sc", "truncate", "touch", "mkdir", "md"}
_SERVICE_VERBS = {"restart", "stop", "start", "reload", "kill", "reboot", "poweroff", "halt", "disable", "enable", "mask", "kickstart", "unload", "load", "bootout", "bootstrap", "remove", "run", "delete", "config"}
_AUTHOR_FILTER_READS = {"log", "shortlog", "blame", "show", "rev-list", "grep", "whatchanged", "annotate"}
_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_PS_NETWORK = {"invoke-webrequest", "invoke-restmethod", "iwr", "irm", "curl", "wget"}
_UPLOAD_CMDS = {"scp", "sftp", "ftp", "tftp", "nc", "ncat", "netcat", "socat", "mail", "mailx", "sendmail", "mutt", "send-mailmessage"}
_GLOBAL_PM = {"brew", "apt", "apt-get", "dnf", "yum", "pacman", "apk", "zypper", "choco", "winget", "scoop", "snap", "port", "gem", "cargo", "go", "pipx", "install-module", "install-package", "install-script"}


def _base(word: str) -> str:
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _is_option(word: str) -> bool:
    return len(word) > 1 and word[0] == "-" and not word[1].isdigit()


GIT_PUSH = "push"


def _git_sub(words: list[str]) -> tuple[str | None, list[str]]:
    """git의 하위 명령과 나머지 인자(`-C dir`, `-c k=v` 같은 전역 옵션은 건너뜀)."""
    i = 1
    while i < len(words):
        w = words[i]
        if w in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"):
            i += 2
            continue
        if _is_option(w):
            i += 1
            continue
        return w.lower(), words[i + 1:]
    return None, []


def _first_cmd(words: list[str]) -> int:
    """환경변수 대입과 래퍼를 건너뛴 실제 명령의 위치."""
    i = 0
    while i < len(words):
        w = words[i]
        if _ASSIGN_WORD.match(w) or _base(w) in _PREFIX_WRAPPERS or (_is_option(w) and i > 0):
            i += 1
            continue
        break
    return i


_PS_RECURSE = re.compile(r"-r(?:e(?:c(?:u(?:r(?:s(?:e)?)?)?)?)?)?(?::.*)?")
_GREP_VALUE_OPTS = {"-e", "-f", "-m", "-a", "-b", "-c", "--regexp", "--file", "--include", "--exclude",
                    "--exclude-dir", "--include-dir", "--max-count", "--after-context", "--before-context", "--context"}


def _find_roots(args: list[str]) -> list[str]:
    """find의 시작 경로: 앞쪽 전역 옵션(-H -L -P)을 건너뛰고 식이 시작하기 전까지의 단어. 없으면 현재 폴더."""
    i = 0
    while i < len(args) and args[i] in ("-H", "-L", "-P"):
        i += 1
    roots = []
    while i < len(args) and not args[i].startswith(("-", "(", "!")):
        roots.append(args[i])
        i += 1
    return roots


def _shallow_find(low: list[str]) -> bool:
    """`-maxdepth 0|1`이면 재귀 탐색이 아니다."""
    for idx, a in enumerate(low):
        if a == "-maxdepth" and idx + 1 < len(low) and low[idx + 1] in ("0", "1"):
            return True
    return False


def _grep_recursive(args: list[str]) -> bool:
    for a in args:
        if a in ("--recursive", "--dereference-recursive"):
            return True
        if a.startswith("-") and not a.startswith("--") and len(a) > 1 and any(c in a[1:] for c in "rR") \
                and not a[1:].isdigit():
            return True
    return False


def _grep_paths(args: list[str]) -> list[str]:
    """grep의 파일·폴더 인자. -e/-f가 없으면 첫 단어는 패턴이다. 없으면 현재 폴더."""
    words: list[str] = []
    has_pattern_opt = False
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        low = a.lower() if a.startswith("--") else a
        if a in ("-e", "-f", "--regexp", "--file") or a.startswith(("--regexp=", "--file=")):
            has_pattern_opt = True
        if a in _GREP_VALUE_OPTS:
            skip = True
            continue
        if _is_option(a) or low == "--":
            continue
        words.append(a)
    return words if has_pattern_opt else words[1:]


def _ps_paths(args: list[str], low: list[str]) -> list[str]:
    """Get-ChildItem의 경로: -Path/-LiteralPath 값, 없으면 첫 위치 인자. 없으면 현재 폴더."""
    paths: list[str] = []
    positional: list[str] = []
    i = 0
    while i < len(args):
        a = low[i]
        if a in ("-path", "-literalpath", "-lp") and i + 1 < len(args):
            paths.append(args[i + 1])
            i += 2
            continue
        if a.startswith(("-path:", "-literalpath:")):
            paths.append(args[i].split(":", 1)[1])
        elif a in ("-filter", "-include", "-exclude", "-depth", "-attributes") and i + 1 < len(args):
            i += 2
            continue
        elif not _is_option(args[i]):
            positional.append(args[i])
        i += 1
    return paths or positional[:1]


def _rel(word: str, workspace: str) -> str | None:
    """작업 공간 기준의 `/` 구분 상대 경로. 밖이거나 변수·글롭이 있으면 None."""
    if any(ch in word for ch in "*?[$%`") or word.startswith("~"):
        return None
    import posixpath

    w = word.replace("\\", "/")
    ws = workspace.replace("\\", "/").rstrip("/")
    if w.startswith("/") or (len(w) > 1 and w[1] == ":"):
        if not (w == ws or w.startswith(ws + "/")):
            return None
        w = w[len(ws):].lstrip("/")
    out = posixpath.normpath(w)
    if out == ".." or out.startswith("../"):
        return None
    return out


class _Assessor:
    def __init__(self, shell: str, workspace: str, home: str, depth: int,
                 created: frozenset[str] = frozenset()) -> None:
        self.shell, self.workspace, self.home, self.depth = shell, workspace, home, depth
        self.created = created  # 이번 세션에서 에이전트가 만든 파일(작업 공간 기준 상대 경로): 삭제 카드 면제
        self.risks: list[Risk] = []

    def add(self, category: str, detail: str, reads: tuple[str, ...] = ()) -> None:
        risk = Risk(category, detail[:200], reads)
        if risk not in self.risks:
            self.risks.append(risk)
        elif reads:
            at = self.risks.index(risk)
            self.risks[at] = Risk(category, risk.detail, tuple(dict.fromkeys((*self.risks[at].reads, *reads))))

    def _sensitive(self, word: str) -> bool:
        values = [word, word.split("=", 1)[1]] if "=" in word else [word]  # `--file=링크`
        return any(is_sensitive_path(v, base=self.workspace, home=self.home) for v in values if v)

    @staticmethod
    def _search_pattern(seg: _Segment) -> int | None:
        """grep·rg 같은 찾기 명령의 찾을 낱말(경로가 아님)의 위치. -e·-f로 따로 주면 None(점검 A 낮음 24)."""
        i = _first_cmd(seg.words)
        if i >= len(seg.words) or _base(seg.words[i]) not in _SEARCH_CMDS:
            return None
        rest = seg.words[i + 1:]
        if any(a in ("-e", "-f", "--regexp", "--file") or a.startswith(("--regexp=", "--file=")) for a in rest):
            return None
        return next((i + 1 + k for k, a in enumerate(rest) if not _is_option(a)), None)

    def _sensitive_reads(self, seg: _Segment) -> tuple[str, ...]:
        """이 조각이 내용을 읽는 민감한 낱말. 지우기·만들기 명령과 복사·이동의 목적지, 출력 리다이렉션은 뺀다."""
        i = _first_cmd(seg.words)
        args, cmd = seg.words[i + 1:], _base(seg.words[i]) if i < len(seg.words) else ""
        pattern = self._search_pattern(seg)
        sources = [a for k, a in enumerate(args, start=i + 1) if k != pattern and not (_is_option(a) and "=" not in a)]
        if cmd in _DELETE or cmd in _WRITERS or cmd in ("chmod", "chown") or (cmd == "find" and "-delete" in args) \
                or (cmd == "sed" and any(a.startswith("-i") for a in args)):
            sources = []
        elif cmd in _COPYMOVE:
            sources = sources[:-1]
        sources += [target for op, target in seg.redirects if op.startswith("<")]
        return tuple(w for w in sources if self._sensitive(w))

    def outside(self, word: str) -> bool:
        """작업 공간 밖이거나(변수 때문에) 알 수 없으면 True."""
        if word.lower() in ("/dev/null", "nul", "$null", "/dev/stdout", "/dev/stderr", "con"):
            return False
        result = inside(word, self.workspace, home=self.home)
        return result is not True

    def paths(self, words: list[str]) -> list[str]:
        return [w for w in words if not _is_option(w) and w != ""]

    # ---- 조각 하나
    def segment(self, seg: _Segment) -> None:
        words = seg.words
        pattern = self._search_pattern(seg)
        checked = [w for k, w in enumerate(words) if k != pattern]  # `grep -r credentials .`의 credentials는 찾을 낱말이다
        if any(self._sensitive(text) for text in [*checked, *(t for _, t in seg.redirects)]):
            self.add("sensitive_read", seg.raw, self._sensitive_reads(seg))
        self._identity(seg)
        for op, target in seg.redirects:
            if op in (">", ">>", "&>", ">|") and self.outside(target):
                self.add("overwrite_outside", seg.raw)
        i = _first_cmd(words)
        if i >= len(words):
            return
        cmd, args = _base(words[i]), words[i + 1:]
        low = [a.lower() for a in args]

        if cmd in _ADMIN:
            self.add("admin", seg.raw)
            rest = [a for a in args if not _is_option(a)]
            if cmd in ("sudo", "doas", "gsudo", "pkexec") and rest:
                self.segment(_Segment(args[args.index(rest[0]):], [], seg.raw))
        if cmd == "start-process" and any("runas" in a for a in low):
            self.add("admin", seg.raw)
        if "with administrator privileges" in seg.raw.lower():
            self.add("admin", seg.raw)

        if cmd in _KILL:
            self.add("process_kill", seg.raw)
        if cmd in ("systemctl", "service", "launchctl", "brew", "sc", "net", "svcadm"):
            self._service(cmd, args, low, seg.raw)
        if cmd in ("shutdown", "reboot", "halt", "poweroff", "restart-computer", "stop-computer", "restart-service", "stop-service", "start-service", "set-service"):
            self.add("restart", seg.raw)

        if cmd in _DELETE:
            targets = self.paths(args)
            if any(self.outside(p) for p in targets):
                self.add("delete_outside", seg.raw)
            elif targets and not self._exempt(targets):
                self.add("delete", seg.raw)
        elif cmd == "find" and ("-delete" in args or "-exec" in args or "-execdir" in args):
            starts = [a for a in args if not _is_option(a)][:1]
            deleting = "-delete" in args or any(_base(a) in _DELETE for a in args)
            if deleting:
                self.add("delete_outside" if starts and self.outside(starts[0]) else "delete", seg.raw)
        elif cmd == "xargs" and any(_base(a) in _DELETE for a in args):
            self.add("delete", seg.raw)
        elif cmd == "git" and self._git_destroys(words):
            self.add("delete", seg.raw)
        if cmd in _COPYMOVE or cmd in _WRITERS:
            if any(self.outside(p) for p in self.paths(args)):
                self.add("overwrite_outside", seg.raw)
        if cmd == "dd":
            for a in args:
                if a.startswith("of=") and self.outside(a[3:]):
                    self.add("overwrite_outside", seg.raw)
        if cmd == "sed" and any(a == "-i" or a.startswith("-i") and not a.startswith("--") for a in args):
            if any(self.outside(p) for p in self.paths(args)[1:]):
                self.add("overwrite_outside", seg.raw)

        self._scan(cmd, args, low, seg.raw)
        self._exfil(cmd, args, low, seg.raw)
        self._install(cmd, args, low, seg.raw)
        if cmd == "security" and any(a in ("find-generic-password", "find-internet-password", "dump-keychain", "export") for a in low):
            self.add("sensitive_read", seg.raw, (seg.raw,))  # 키체인·자격 증명 명령
        if cmd in ("cmdkey", "vaultcmd", "mimikatz"):
            self.add("sensitive_read", seg.raw, (seg.raw,))  # 키체인·자격 증명 명령
        # 다른 셸이나 평가 함수에 문자열로 넘긴 명령도 같은 눈으로 본다
        if cmd in ("bash", "sh", "zsh", "dash", "ksh", "fish") and "-c" in args:
            self._nested(args[args.index("-c") + 1:][:1], "posix")
        if cmd in ("powershell", "pwsh") and any(a in ("-command", "-c") for a in low):
            self._nested(args[low.index("-command" if "-command" in low else "-c") + 1:], "powershell")
        if cmd in ("eval", "invoke-expression", "iex") and args:
            self._nested([" ".join(args)], self.shell)

    def _exempt(self, targets: list[str]) -> bool:
        """모든 대상이 이번 세션에서 에이전트가 만든 파일(글롭 없음, 정확히 일치)이면 카드를 면제한다."""
        if not self.created:
            return False
        rels = [_rel(t, self.workspace) for t in targets]
        return all(r is not None and r in self.created for r in rels)

    @staticmethod
    def _git_destroys(words: list[str]) -> bool:
        sub, rest = _git_sub(words)
        low = [r.lower() for r in rest]
        if sub == "clean":
            return not any(a in ("-n", "--dry-run") or (a.startswith("-") and not a.startswith("--") and "n" in a[1:])
                           for a in low)
        if sub == "reset":
            return "--hard" in low
        if sub == "checkout":
            return "--" in rest and "." in rest[rest.index("--") + 1:]
        return False

    def _scan(self, cmd: str, args: list[str], low: list[str], raw: str) -> None:
        """작업 공간 밖을 재귀로 훑는 명령(find, grep -r, ls -R, Get-ChildItem -Recurse). 읽기 전용이어도 경고한다.

        밖이거나(변수 때문에) 알 수 없는 시작 경로가 하나라도 있으면 경고한다. 경로가 없으면 현재 폴더(작업 공간)다."""
        roots: list[str] | None = None
        if cmd == "find":
            roots = [] if _shallow_find(low) else _find_roots(args)
        elif cmd in ("grep", "egrep", "fgrep", "rgrep") and (cmd == "rgrep" or _grep_recursive(args)):
            roots = _grep_paths(args)
        elif cmd in ("get-childitem", "gci") or (cmd in ("dir", "ls") and self.shell == "powershell"):
            if any(_PS_RECURSE.fullmatch(a) for a in low):
                roots = _ps_paths(args, low)
        elif cmd == "ls" and any(
            a == "--recursive" or (a.startswith("-") and not a.startswith("--") and "R" in a) for a in args
        ):
            roots = [a for a in args if not _is_option(a)]
        if roots and any(self.outside(p) for p in roots):
            self.add("scan_outside", raw)

    def _nested(self, texts: list[str], shell: str) -> None:
        if self.depth >= 3:
            return
        for text in texts:
            for risk in assess(text, shell=shell, workspace=self.workspace, home=self.home, _depth=self.depth + 1,
                               created=self.created):
                self.add(risk.category, risk.detail, risk.reads)

    def _identity(self, seg: _Segment) -> None:
        raw = seg.raw
        words_low = [w.lower() for w in seg.words]
        is_git = any(_base(w) == "git" for w in seg.words)
        if re.search(r"\bGIT_(?:AUTHOR|COMMITTER)_(?:NAME|EMAIL|DATE)\b", raw, re.I):
            self.add("git_identity", raw)
        if is_git:
            sub, _ = _git_sub(seg.words[next((i for i, w in enumerate(seg.words) if _base(w) == "git"), 0):])
            # log/shortlog/blame의 --author는 이력을 거르는 읽기용 옵션이라 경고하지 않는다
            if sub not in _AUTHOR_FILTER_READS and any(w == "--author" or w.startswith("--author=") for w in seg.words):
                self.add("git_identity", raw)
            if re.search(r"(?:^|\s)-c\s*user\.(?:name|email)\b", raw) or re.search(r"-c\s*['\"]?user\.(?:name|email)", raw):
                self.add("git_identity", raw)
            if "config" in words_low and any(w.startswith("user.") for w in words_low):
                self.add("git_identity", raw)

    def _service(self, cmd: str, args: list[str], low: list[str], raw: str) -> None:
        verbs = [a for a in low if not _is_option(a)]
        if cmd == "systemctl" and verbs and verbs[0] in _SERVICE_VERBS:
            self.add("process_kill" if verbs[0] == "kill" else "restart", raw)
        elif cmd == "service" and len(verbs) >= 2 and verbs[1] in _SERVICE_VERBS:
            self.add("restart", raw)
        elif cmd == "launchctl" and verbs and verbs[0] in _SERVICE_VERBS:
            self.add("restart", raw)
        elif cmd == "brew" and len(verbs) >= 2 and verbs[0] == "services" and verbs[1] in _SERVICE_VERBS:
            self.add("restart", raw)
        elif cmd in ("sc", "net") and verbs and verbs[0] in ("stop", "start", "delete", "config", "pause"):
            self.add("restart", raw)
        elif cmd == "svcadm" and verbs and verbs[0] in _SERVICE_VERBS:
            self.add("restart", raw)

    def _exfil(self, cmd: str, args: list[str], low: list[str], raw: str) -> None:
        if cmd == "curl":  # PowerShell 6+에서 curl은 curl.exe다(별칭이 아님). 두 형식을 모두 본다
            self._curl_upload(args, raw)
            if self.shell == "powershell":
                self._ps_upload(low, raw)
        elif cmd in _PS_NETWORK and self.shell == "powershell":
            self._ps_upload(low, raw)
        elif cmd == "wget":
            for a in args:
                if re.match(r"--(?:post-data|post-file|body-data|body-file)\b", a) or re.match(r"--method=(?:POST|PUT|PATCH|DELETE)", a, re.I):
                    self.add("exfil", raw)
        elif cmd in _PS_NETWORK:
            self._ps_upload(low, raw)
        elif cmd in _UPLOAD_CMDS:
            self.add("exfil", raw)
        elif cmd == "rsync":
            if any(re.search(r"^rsync://|^[^/\\\s]+@[^/\\\s]+:|^[A-Za-z0-9][A-Za-z0-9.\-]{1,}:[^/\\]", w) and not re.match(r"^[A-Za-z]:[\\/]", w) for w in args if not _is_option(w)):
                self.add("exfil", raw)
        elif cmd == "git":
            sub, _ = _git_sub([cmd, *args])
            if sub == GIT_PUSH:
                self.add("exfil", raw)
        elif cmd == "aws" and len(low) >= 2 and low[0] == "s3" and low[1] in ("cp", "sync", "mv", "rm"):
            self.add("exfil", raw)
        elif cmd == "gsutil" and any(a in ("cp", "rsync", "mv", "rm") for a in low[:2]):
            self.add("exfil", raw)
        elif cmd in ("npm", "yarn", "pnpm", "cargo") and "publish" in low[:2]:
            self.add("exfil", raw)
        elif cmd == "docker" and "push" in low[:2]:
            self.add("exfil", raw)
        elif cmd == "twine" and "upload" in low[:2]:
            self.add("exfil", raw)
        elif cmd == "gh" and len(low) >= 2 and low[0] in ("release", "gist", "pr", "issue") and low[1] in ("create", "upload", "edit", "comment", "merge", "close"):
            self.add("exfil", raw)

    def _curl_upload(self, args: list[str], raw: str) -> None:
        for idx, a in enumerate(args):
            if re.fullmatch(r"-d.*|-F.*|-T.*|--data(?:-[a-z]+)?(?:=.*)?|--form(?:-string)?(?:=.*)?|--upload-file(?:=.*)?|--json(?:=.*)?", a):
                self.add("exfil", raw)
            if a == "-X" and idx + 1 < len(args) and args[idx + 1].upper() in _WRITE_METHODS:
                self.add("exfil", raw)
            if re.fullmatch(r"-X(?:POST|PUT|PATCH|DELETE)|--request=(?:POST|PUT|PATCH|DELETE)", a, re.I):
                self.add("exfil", raw)

    def _ps_upload(self, low: list[str], raw: str) -> None:
        for idx, a in enumerate(low):
            if a in ("-body", "-infile"):
                self.add("exfil", raw)
            if a == "-method" and idx + 1 < len(low) and low[idx + 1].upper() in _WRITE_METHODS:
                self.add("exfil", raw)

    def _install(self, cmd: str, args: list[str], low: list[str], raw: str) -> None:
        verbs = [a for a in low if not _is_option(a)]
        if cmd in ("npm", "yarn", "pnpm"):
            if "-g" in low or "--global" in low or (cmd == "yarn" and verbs[:1] == ["global"]):
                self.add("global_install", raw)
        elif cmd in ("pip", "pip3", "python", "python3", "py"):
            if "install" in low and ("--user" in low or "--break-system-packages" in low):
                self.add("global_install", raw)
        elif cmd in _GLOBAL_PM:
            if cmd == "go":
                if verbs[:1] == ["install"]:
                    self.add("global_install", raw)
            elif cmd in ("gem",):
                if verbs[:1] == ["install"] and "--user-install" not in low:
                    self.add("global_install", raw)
            elif cmd in ("brew", "choco", "winget", "scoop", "apt", "apt-get", "dnf", "yum", "zypper", "snap", "port", "cargo", "pipx"):
                if verbs[:1] and verbs[0] in ("install", "upgrade", "reinstall", "add", "update"):
                    if cmd in ("apt", "apt-get") and verbs[0] == "update":
                        return
                    self.add("global_install", raw)
            elif cmd == "pacman":
                if any(a.startswith("-s") and "s" in a[1:] and not a.startswith("--") for a in low) or "-s" in low:
                    self.add("global_install", raw)
            elif cmd == "apk":
                if verbs[:1] == ["add"]:
                    self.add("global_install", raw)
            else:  # PowerShell 모듈
                self.add("global_install", raw)


_SUBST = [re.compile(r"\$\(([^()]*)\)"), re.compile(r"`([^`]*)`"), re.compile(r"\$\(\s*([^()]*)\s*\)")]


def _resolved(seg: _Segment, home: str) -> _Segment:
    """판정 전에 `~`, `$HOME`, `%USERPROFILE%`, `$env:USERPROFILE`을 홈 경로로 푼다(`--opt=값`의 값도)."""
    def fix(word: str) -> str:
        if _is_option(word) and "=" in word:
            name, value = word.split("=", 1)
            return f"{name}={resolve_home(value, home=home)}"
        return resolve_home(word, home=home)

    return _Segment([fix(w) for w in seg.words], [(op, fix(t)) for op, t in seg.redirects], seg.raw, seg.piped)


def assess(command: str, *, shell: str, workspace: str, home: str | None = None, _depth: int = 0,
           created: frozenset[str] = frozenset()) -> list[Risk]:
    """명령 한 줄(여러 조각 가능)의 위험 목록. 비어 있으면 경고하지 않는다.

    created: 이번 세션에서 에이전트가 만든 파일(작업 공간 기준 상대 경로). 이것만 지우는 rm은 삭제 카드를 면제한다."""
    home = home if home is not None else os.path.expanduser("~")
    assessor = _Assessor(shell, workspace, home, _depth, created)
    for seg in _split(command, shell):
        assessor.segment(_resolved(seg, home))
    if _depth < 3:
        for pattern in (_SUBST[0], _SUBST[1]) if shell != "powershell" else (_SUBST[0],):
            for m in pattern.finditer(command):
                for risk in assess(m.group(1), shell=shell, workspace=workspace, home=home, _depth=_depth + 1,
                                   created=created):
                    assessor.add(risk.category, risk.detail, risk.reads)
    return assessor.risks


# ------------------------------------------------------------------ 안전 목록(점검 A S1)
# 기본 모드에서 에이전트가 만든 셸 명령은 조각 하나하나가 이 목록에 있을 때만 카드 없이 진행한다. 목록 밖이면 카드로 묻는다.
# 목록은 읽기·점검과 흔한 개발 확인(테스트, 린트)뿐이다. 다른 프로그램을 실행하거나 파일을 쓰는 옵션이 있으면 목록 밖으로 본다.
_SAFE_ANYWHERE = frozenset({  # 읽기·출력만 한다(작업 공간 밖 읽기는 지금처럼 허용하고, 민감한 경로는 따로 묻는다)
    "ls", "cat", "head", "tail", "wc", "pwd", "echo", "printf", "true", "false", "which", "type", "date", "stat",
    "file", "diff", "cmp", "cut", "tr", "nl", "du", "df", "basename", "dirname", "realpath", "readlink", "whoami",
    "uname", "md5sum", "sha1sum", "sha256sum", "shasum", "test", "[", "jq", "sort", "uniq",
    "get-childitem", "gci", "dir", "get-content", "gc", "select-string", "sls", "get-location", "gl",
    "write-output", "test-path", "get-item", "gi", "get-date", "resolve-path",
})
_SAFE_WRITERS = frozenset({"mkdir", "touch", "cp", "mv", "tee"})  # 작업 공간 안에서만(파일 도구의 수정과 같은 중위험)
_FIND_BAD = frozenset({"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"})
_SAFE_ASSIGN = frozenset({"PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "NO_COLOR", "LANG", "LC_ALL", "TZ", "COLUMNS", "CI"})
_SAFE_GIT = frozenset({"status", "diff", "log", "show", "branch", "rev-parse", "ls-files", "blame", "describe", "shortlog",
                       "grep", "remote"})
_GIT_BAD = ("--output", "--ext-diff", "--open-files-in-pager", "-O")  # 파일 쓰기·다른 프로그램 실행
_GIT_BRANCH_LIST = frozenset({"-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose", "--list", "-l", "--show-current",
                              "--no-color", "--color", "--contains", "--merged", "--no-merged", "--points-at", "--column",
                              "--no-column"})
_RG_VALUE_OPTS = frozenset({"-e", "-f", "-g", "--glob", "--iglob", "-t", "--type", "-T", "--type-not", "-m", "--max-count",
                            "-A", "-B", "-C", "--after-context", "--before-context", "--context", "-E", "--encoding",
                            "-M", "--max-columns", "-j", "--threads", "--type-add", "-r", "--replace", "--sort", "--sortr",
                            "-d", "--max-depth", "--max-filesize", "--color", "--colors"})
_VERSION_TOOLS = frozenset({"node", "npm", "pip", "pip3", "git", "ruff", "pytest", "mypy", "uv", "cargo", "rustc", "deno",
                            "bun", "java", "go", "swift", "swiftc", "xcodebuild", "xcrun", "xcode-select", "clang",
                            "clang++", "gcc", "g++", "cc", "make", "cmake", "dotnet", "ruby", "perl", "php",
                            "pkg-config", "brew", "sw_vers"})
_PYTHON = re.compile(r"python[0-9.]*|py")
_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish", "csh", "tcsh"})
_STDIN_RUNNERS = _SHELLS | {"perl", "ruby", "node", "php", "deno", "bun", "pwsh", "powershell", "iex", "invoke-expression",
                            "cmd", "osascript"}
_SCHEDULE_READ = {"crontab": {"-l"}, "launchctl": {"list", "print", "print-disabled", "version", "help", "blame"},
                  "systemctl": {"status", "show", "cat", "is-active", "is-enabled", "is-failed", "list-units",
                                "list-unit-files", "list-timers", "list-sockets", "help"},
                  "schtasks": {"/query"}}
_PKG_VERBS = {"pip": {"install", "download", "wheel"}, "pip3": {"install", "download", "wheel"}, "pipx": {"install", "run"},
              "npm": {"install", "i", "add", "ci", "exec", "x"}, "pnpm": {"install", "i", "add", "dlx"},
              "yarn": {"install", "add", "dlx"}, "bun": {"install", "i", "add", "x"}, "npx": None, "bunx": None,
              "poetry": {"install", "add"}, "conda": {"install"}, "mamba": {"install"}, "gem": {"install"},
              "cargo": {"install"}, "go": {"install", "get"}}


_PKG_VALUE_OPTS = frozenset({"-r", "--requirement", "-c", "--constraint", "-i", "--index-url", "--extra-index-url", "--registry",
                             "-t", "--target", "--prefix", "--root", "-e", "--editable", "-f", "--find-links", "--python",
                             "--cache", "--cache-dir", "--proxy", "--platform", "--only-binary", "--no-binary"})


def package_installs(command: str, *, shell: str) -> list[str]:
    """명령에서 패키지 설치 조각을 뽑아 `관리자: 이름 이름==버전` 줄로 돌려준다(자동 처리 요약에 이름을 보이려고).

    지정한 이름만 보인다: 이름이 없으면(`npm install`, `-r 파일`) 그렇다고 적는다. 판정에는 쓰지 않는다."""
    out: list[str] = []
    for seg in _split(command, shell):
        i = _first_cmd(seg.words)
        if i >= len(seg.words):
            continue
        cmd, args = _base(seg.words[i]), seg.words[i + 1:]
        if _kind(cmd, args, [a.lower() for a in args], seg) != "package_install":
            continue
        names: list[str] = []
        skip = False
        verb_seen = False
        for word in args:
            if skip:
                skip = False
                continue
            if _is_option(word):
                skip = "=" not in word and word in _PKG_VALUE_OPTS
                continue
            if not verb_seen and word.lower() in ("install", "i", "add", "pip", "-m", "download", "wheel", "tool", "dlx", "x", "exec"):
                if word.lower() != "pip":
                    verb_seen = True
                continue
            verb_seen = True
            names.append(word)
        label = "python -m pip" if _PYTHON.fullmatch(cmd) else cmd
        out.append(f"{label}: " + (" ".join(names)[:120] if names else "(이름 지정 없음: 요구 파일 또는 프로젝트 목록)"))
    return out


def _short_cluster_has(args: list[str], letters: str) -> bool:
    """첫 위치 인자 앞의 짧은 옵션 묶음(`-ne`, `-Bc`)에 letters 가운데 하나가 있는가."""
    for a in args:
        if not _is_option(a):
            return False
        if not a.startswith("--") and any(c in a[1:] for c in letters):
            return True
    return False


def _pathish(word: str) -> bool:
    w = word.replace("\\", "/")
    return w.startswith(("/", "~", "$")) or bool(re.match(r"^[A-Za-z]:/", w)) or ".." in w.split("/")


# 권한 래퍼: 뒤의 명령을 관리자 권한으로 실행한다. `| sudo bash`처럼 파이프를 받는 쪽이 래퍼이면 그 뒤의 명령을 본다.
_PRIV_WRAPPERS = frozenset({"sudo", "doas", "gsudo", "pkexec"})
# 다음 낱말을 값으로 받는 옵션(붙여 쓴 `-uroot`, `--user=root`도 된다)
_PRIV_VALUE_OPTS = {
    "sudo": frozenset({"-u", "-g", "-C", "-h", "-p", "-r", "-t", "-U", "-D", "-R", "-T",
                        "--user", "--group", "--close-from", "--host", "--prompt", "--role", "--type", "--other-user",
                        "--chdir", "--chroot", "--command-timeout"}),
    "doas": frozenset({"-u", "-C"}),
    "gsudo": frozenset({"-u", "--user", "--username", "--integrity", "--loglevel"}),
    "pkexec": frozenset({"--user"}),
}
# 명령 없이 쓰면 셸을 띄우는 옵션(sudo -s, sudo -i, doas -s)
_PRIV_SHELL_OPTS = {
    "sudo": frozenset({"-s", "--shell", "-i", "--login"}),
    "doas": frozenset({"-s"}),
    "gsudo": frozenset(),
    "pkexec": frozenset(),
}


def _after_priv_wrappers(words: list[str]) -> tuple[list[str], bool, bool] | None:
    """파이프를 받는 조각이 권한 래퍼(sudo·doas·gsudo·pkexec)로 시작하면 래퍼와 그 옵션을 걷어 낸 나머지 낱말.

    둘째 값은 명령 없이 셸을 띄우는 옵션(-s·-i)이 있었는가, 셋째 값은 래퍼 뒤에 낱말이 하나도 없었는가.
    래퍼로 시작하지 않으면 None.
    env 같은 앞 래퍼와 환경변수 대입은 기존 `_first_cmd`가 건너뛴다(`sudo env bash`, `env sudo bash`)."""
    i = _first_cmd(words)
    if i >= len(words) or _base(words[i]) not in _PRIV_WRAPPERS:
        return None
    shell_opt = False
    while i < len(words) and _base(words[i]) in _PRIV_WRAPPERS:
        wrapper = _base(words[i])
        value_opts, shell_opts = _PRIV_VALUE_OPTS[wrapper], _PRIV_SHELL_OPTS[wrapper]
        i += 1
        while i < len(words):
            w = words[i]
            if w == "--":
                i += 1
                break
            if _ASSIGN_WORD.match(w):
                i += 1
                continue
            if len(w) < 2 or w[0] != "-" or w == "-":
                break
            if w in shell_opts:
                shell_opt = True
                i += 1
                continue
            if w in value_opts:
                i += 2  # 값이 다음 낱말
                continue
            if w.startswith("--"):
                i += 1  # `--user=root`처럼 값이 붙었거나 값이 없는 긴 옵션
                continue
            # 짧은 옵션 묶음(`-Eu root`): 값을 받는 글자가 나오면 그 뒤(없으면 다음 낱말)가 값이다
            takes_next = False
            for k, ch in enumerate(w[1:], start=1):
                if f"-{ch}" in shell_opts:
                    shell_opt = True
                if f"-{ch}" in value_opts:
                    takes_next = k == len(w) - 1
                    break
            i += 2 if takes_next else 1
        tail = words[i:]
        j = _first_cmd(tail)  # 래퍼 뒤의 env·nohup 같은 앞 래퍼
        rest = tail[j:]
        if rest and _base(rest[0]) in _PRIV_WRAPPERS:
            i += j
            continue
        return rest, shell_opt, not tail
    return words[i:], shell_opt, i >= len(words)


def _priv_pipe_shell(seg: _Segment) -> bool:
    """`| sudo bash`처럼 권한 래퍼 뒤에서 파이프로 받은 글을 셸·해석기가 실행하는가. 기존 pipe_shell 규칙(`_kind`)을 그대로 쓴다."""
    if not seg.piped:
        return False
    got = _after_priv_wrappers(seg.words)
    if got is None:
        return False
    rest, shell_opt, bare = got
    if not rest:
        # `sudo -s`: 셸이 파이프를 읽는다. `sudo -s env`처럼 뒤에 명령 아닌 낱말이 있으면 그 셸이 -c로 실행하므로 아니다
        return shell_opt and bare
    inner = _Segment(rest, [], seg.raw, True)
    j = _first_cmd(rest)
    if j >= len(rest):
        return False
    cmd, args = _base(rest[j]), rest[j + 1:]
    return _kind(cmd, args, [a.lower() for a in args], inner) == "pipe_shell"


def _kind(cmd: str, args: list[str], low: list[str], seg: _Segment) -> str | None:
    """조각이 카드에 이유로 보일 만한 종류(해석기 한 줄, 셸로 넣기, eval, 패키지 설치, 예약 등록)."""
    positional = [a for a in args if not _is_option(a) and a != "-"]
    if seg.piped and (cmd in _STDIN_RUNNERS or _PYTHON.fullmatch(cmd)):
        if not positional or cmd in ("iex", "invoke-expression"):
            return "pipe_shell"
    if _PYTHON.fullmatch(cmd) and _short_cluster_has(args, "c"):
        return "inline_code"
    if cmd in ("node", "deno", "bun") and (any(a in ("-e", "--eval", "-p", "--print") or a.startswith(("--eval=", "--print="))
                                               for a in args) or low[:1] == ["eval"]):
        return "inline_code"
    if (cmd == "perl" and _short_cluster_has(args, "eE")) or (cmd == "ruby" and _short_cluster_has(args, "e")):
        return "inline_code"
    if (cmd == "php" and "-r" in args) or (cmd == "osascript" and "-e" in args) or (cmd == "cmd" and "/c" in low):
        return "inline_code"
    if cmd in _SHELLS and _short_cluster_has(args, "c"):
        return "inline_code"
    if cmd in ("powershell", "pwsh") and any(a in ("-c", "-command", "-e", "-ec", "-encodedcommand") for a in low):
        return "inline_code"
    if cmd in ("eval", "source", ".", "invoke-expression", "iex"):
        return "eval"
    verbs = [a for a in low if not _is_option(a)]
    pkg = _PKG_VERBS.get(cmd, ())
    if pkg is None or (pkg and verbs[:1] and verbs[0] in pkg) or (cmd == "yarn" and not verbs):
        return "package_install"
    if _PYTHON.fullmatch(cmd) and low[:2] == ["-m", "pip"] and len(verbs) > 1 and verbs[1] in ("install", "download"):
        return "package_install"
    if cmd == "uv" and (verbs[:2] == ["pip", "install"] or verbs[:1] in (["add"], ["sync"]) or verbs[:2] == ["tool", "install"]):
        return "package_install"
    if cmd in _GLOBAL_PM and verbs[:1] and verbs[0] in ("install", "add", "upgrade", "reinstall"):
        return "package_install"
    if cmd == "systemd-run" and any(a.startswith("--on-") for a in low):
        return "schedule"  # 타이머를 만든다
    if cmd in ("at", "batch", "register-scheduledtask", "set-scheduledtask", "new-scheduledtask", "unregister-scheduledtask"):
        return "schedule"
    if cmd in _SCHEDULE_READ:
        first = next((a for a in low if not (_is_option(a) and cmd not in ("crontab", "schtasks"))), None)
        if first not in _SCHEDULE_READ[cmd]:
            return "schedule"
    return None


# 2F-58: 묻지 않는 pip 조회. 적힌 옵션만 안전하다(--log·--python·--index-url·--outdated 같은 것은 목록 밖)
_PIP_COMMON = frozenset({"--disable-pip-version-check", "-v", "--verbose", "-q", "--quiet"})
_PIP_QUERY = {
    "list": frozenset({"-l", "--local", "--user", "--not-required", "-e", "--editable", "--exclude-editable", "--include-editable"}),
    "show": frozenset({"-f", "--files"}),
    "freeze": frozenset({"--all", "-l", "--local", "--user", "--exclude-editable"}),
}
_PIP_VALUE_OPTS = {"list": frozenset({"--format", "--exclude"}), "show": frozenset(), "freeze": frozenset({"--exclude"})}
_PACKAGE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _pip_query(words: list[str]) -> bool:
    """`pip list|show|freeze`, `python -m pip …`. 경로로 부른 실행 파일(`./pip`)은 아니다."""
    if words[:1] in (["pip"], ["pip3"]):
        rest = words[1:]
    elif words[1:3] == ["-m", "pip"] and _PYTHON.fullmatch(words[0]):
        rest = words[3:]
    else:
        return False
    sub = rest[0] if rest else ""
    if sub not in _PIP_QUERY:
        return False
    skip = False
    for a in rest[1:]:
        if skip:
            skip = False
        elif a in _PIP_VALUE_OPTS[sub]:
            skip = True
        elif a.split("=", 1)[0] in _PIP_VALUE_OPTS[sub] or a in _PIP_QUERY[sub] or a in _PIP_COMMON:
            continue
        elif sub != "show" or not _PACKAGE_NAME.fullmatch(a):
            return False
    return True


class _Vetter:
    def __init__(self, shell: str, workspace: str, home: str, created: frozenset[str], *, moved: bool = False) -> None:
        self.a = _Assessor(shell, workspace, home, 0, created)
        # 2F-58: git add·commit은 작업 폴더가 git 저장소이고, 명령 안에서 폴더를 옮기지 않을 때만(인자 없는 cd는 홈으로 간다)
        self.repo_here = not moved and os.path.exists(os.path.join(workspace, ".git"))

    def _git_record(self, words: list[str]) -> bool:
        """작업 폴더 안 경로의 `git add`와 `git commit -m|-am`. 그 밖의 옵션(--amend, --no-verify, --author …)은 목록 밖."""
        if not self.repo_here:
            return False
        sub, rest = words[1], words[2:]
        if sub == "add":
            paths = [a for a in rest if a != "--"]
            return bool(paths) and not any(a.startswith(("-", ":")) for a in paths) and self.inside_all(paths)
        i, message = 0, False
        while i < len(rest):
            if rest[i] in ("-m", "-am") and i + 1 < len(rest):
                message, i = True, i + 2
            elif rest[i] == "-a":
                i += 1
            else:
                return False
        return message

    def inside_all(self, words: list[str]) -> bool:
        """경로처럼 보이는 단어(`--opt=값`의 값 포함)가 모두 작업 공간 안인가."""
        for w in words:
            value = w.split("=", 1)[1] if _is_option(w) and "=" in w else w
            if value and (_pathish(value) or not _is_option(w)) and self.a.outside(value):
                return False
        return True

    def safe(self, seg: _Segment) -> bool:
        words = seg.words
        i = _first_cmd(words)
        for w in words[:i]:
            if _ASSIGN_WORD.match(w) and w.split("=", 1)[0].removeprefix("$env:") not in _SAFE_ASSIGN:
                return False  # PATH=…, GIT_EXTERNAL_DIFF=… 같은 대입은 안전한 명령도 다른 프로그램을 부르게 한다
        if i >= len(words):
            return True
        cmd, args = _base(words[i]), words[i + 1:]
        low = [a.lower() for a in args]
        if words[:2] == ["command", "-v"] and len(words) == 3 and _SIMPLE_NAME.fullmatch(words[2]):
            return True  # 이름이 단순 낱말일 때만(변수·경로·여러 이름은 목록 밖)
        if args in (["--version"], ["-V"], ["-v"], ["version"], ["-version"]) and (cmd in _VERSION_TOOLS or _PYTHON.fullmatch(cmd)):
            return True
        if i == 0 and _pip_query(words):  # 앞에 환경변수 대입이나 감싸는 명령이 있으면 목록 밖
            return True
        if i == 0 and words[0] == "git" and words[1:2] in (["add"], ["commit"]):
            return self._git_record(words)
        if cmd == "xcrun" and low[:1] and low[0] in ("--show-sdk-path", "--show-sdk-version", "--show-sdk-platform-path", "--show-sdk-build-version", "--find"):
            return self.inside_all(args[1:])
        if cmd == "xcode-select" and low in (["-p"], ["--print-path"], ["-v"], ["--version"]):
            return True
        if cmd == "xcodebuild" and low in (["-version"], ["-showsdks"]):
            return True
        if cmd == "sw_vers" and all(a in ("-productName", "-productVersion", "-buildVersion", "-productVersionExtra") for a in args):
            return True
        if cmd == "pkg-config" and any(a in ("--version", "--modversion", "--exists", "--cflags", "--libs", "--list-all") for a in args):
            return self.inside_all(args)
        if cmd in _SAFE_ANYWHERE:
            if cmd == "sort":
                return not any(a.startswith(("--compress-program", "--output")) or (
                    a.startswith("-") and not a.startswith("--") and "o" in a[1:]) for a in args)
            if cmd == "uniq":
                first = next((i for i, a in enumerate(args) if not _is_option(a)), len(args))
                return len(args) - first <= 1  # 두 번째 위치 인자는 출력 파일(BSD는 뒤의 -x도 파일 이름)
            return True
        if cmd == "find":
            return not any(a.lower() in _FIND_BAD for a in args)
        if cmd in _SAFE_WRITERS:
            paths = [a for a in args if not _is_option(a)]
            return self.inside_all(paths) and not any(".git" in a.replace("\\", "/").split("/") for a in paths)
        if cmd in _DELETE:  # 이번 세션에 에이전트가 만든 파일만 지우는 rm(삭제 카드 면제와 같은 기준)
            targets = self.a.paths(args)
            return bool(targets) and self.a._exempt(targets)
        if cmd in ("grep", "egrep", "fgrep"):
            return self.inside_all(_grep_paths(args))
        if cmd == "rg":
            return not any(a.startswith(("--pre", "--hostname-bin")) for a in args) and self.inside_all(self._rg_paths(args))
        if cmd == "cd":
            return self.inside_all([a for a in args if not _is_option(a)])
        if cmd == "git":
            return self._git(words[i:])
        if _PYTHON.fullmatch(cmd) and low[:1] == ["-m"] and len(args) > 1:
            cmd, args, low = args[1].lower(), args[2:], low[2:]
        if cmd in ("pytest", "py.test", "mypy"):
            return self.inside_all(args)
        if cmd == "ruff":
            ok = (low[:1] == ["check"] and not any(a.startswith(("--fix", "--unsafe-fixes", "--add-noqa", "--watch"))
                                                    or a == "-w" for a in low)) \
                or (low[:1] == ["format"] and any(a in ("--check", "--diff") for a in low))
            return ok and self.inside_all(args[1:])
        return False

    @staticmethod
    def _rg_paths(args: list[str]) -> list[str]:
        words, skip, has_pattern = [], False, False
        for a in args:
            if skip:
                skip = False
                continue
            if a in ("-e", "-f", "--regexp", "--file") or a.startswith(("--regexp=", "--file=")):
                has_pattern = True
            if a in _RG_VALUE_OPTS:
                skip = True
                continue
            if _is_option(a) or a == "--":
                continue
            words.append(a)
        return words if has_pattern else words[1:]

    def _git(self, words: list[str]) -> bool:
        i = 1
        while i < len(words) and _is_option(words[i]):
            w = words[i]
            if w.startswith(("-c", "--config-env", "--exec-path")):
                return False  # 설정으로 다른 프로그램을 부를 수 있다(core.pager, core.fsmonitor 등)
            if w == "-C":
                if i + 1 >= len(words) or not self.inside_all([words[i + 1]]):
                    return False
                i += 2
                continue
            i += 1
        if i >= len(words) or words[i].lower() not in _SAFE_GIT:
            return False
        sub, rest = words[i].lower(), words[i + 1:]
        if any(r.startswith(_GIT_BAD) for r in rest):
            return False
        if not self.inside_all([r for r in rest if _pathish(r.split("=", 1)[-1])]):
            return False
        if sub == "branch":
            opts = [r for r in rest if _is_option(r)]
            if any(o.split("=", 1)[0] not in _GIT_BRANCH_LIST and not o.startswith(("--sort", "--format")) for o in opts):
                return False
            listing = {"--list", "-l", "--contains", "--merged", "--no-merged", "--points-at"}
            return len(opts) == len(rest) or any(o.split("=", 1)[0] in listing for o in opts)
        if sub == "remote":
            return all(r in ("-v", "--verbose") for r in rest) or rest[:1] == ["get-url"]
        return True


def _opaque(command: str, shell: str) -> bool:
    """명령 치환·프로세스 치환·스크립트 블록처럼 글자만으로 무엇이 실행될지 알 수 없는 부분이 있는가."""
    marks = ("$(", "@(", "(", "{") if shell == "powershell" else ("$(", "`", "<(", ">(")
    return any(m in command for m in marks)


_SIMPLE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]*")
_NO_FILE = frozenset({"/dev/null", "nul", "$null"})


def _ungroup(command: str) -> str | None:
    """`( … )` 묶음의 괄호를 떼어 안쪽 명령을 보통 조각처럼 판정하게 한다(셸 전용). 묶음이 없거나 읽을 수 없으면 None.

    명령이 놓일 자리의 `(`만 묶음으로 본다. `((`(산술), 짝이 안 맞는 괄호는 읽지 않는다(그대로 목록 밖).
    `$(…)`·백틱은 따로 `_opaque`가 막는다."""
    out: list[str] = []
    depth, grouped, at_cmd = 0, False, True
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if ch in "'\"":
            j = i + 1
            while j < n and command[j] != ch:
                j += 2 if ch == '"' and command[j] == "\\" else 1
            out.append(command[i:j + 1])
            i, at_cmd = j + 1, False
            continue
        if ch == "\\":
            out.append(command[i:i + 2])
            i, at_cmd = i + 2, False
            continue
        if ch == "(" and at_cmd:
            if command[i + 1:i + 2] == "(":
                return None
            depth, grouped = depth + 1, True
            out.append(" ")
            i += 1
            continue
        if ch == ")" and depth > 0:
            depth -= 1
            out.append(" ")
            i += 1
            at_cmd = False
            continue
        if ch in "\n;&|":
            at_cmd = True
        elif ch not in " \t\r":
            at_cmd = False
        out.append(ch)
        i += 1
    return "".join(out) if grouped and depth == 0 else None


def unvetted(command: str, *, shell: str, workspace: str, home: str | None = None,
             created: frozenset[str] = frozenset()) -> list[Risk]:
    """안전 목록에 없는 부분과 그 이유. 비어 있으면 조각 하나하나가 안전 목록(읽기·점검·테스트)에 있다.

    assess()와 달리 위험을 찾았다는 뜻이 아니다. 기본 모드에서 에이전트가 만든 셸 명령을 카드 없이 진행할지 정하는 데 쓴다.
    created: 이번 세션에서 에이전트가 만든 파일(assess와 같음). 이것만 지우는 rm은 목록 안으로 본다."""
    home = home if home is not None else os.path.expanduser("~")
    original = command
    ungrouped = None if shell == "powershell" else _ungroup(command)
    if ungrouped is not None:
        command = ungrouped
    moved = any(_first_cmd(s.words) < len(s.words) and _base(s.words[_first_cmd(s.words)]) in ("cd", "pushd", "set-location")
                for s in _split(command, shell))
    vetter = _Vetter(shell, workspace, home, created, moved=moved)
    found: list[Risk] = []

    def add(category: str, detail: str) -> None:
        risk = Risk(category, detail[:200])
        if risk not in found:
            found.append(risk)

    for seg in _split(command, shell):
        seg = _resolved(seg, home)
        i = _first_cmd(seg.words)
        if seg.words[:1] and _base(seg.words[0]) == "exec" and i < len(seg.words):
            add("eval", seg.raw)
        if i < len(seg.words):
            cmd, args = _base(seg.words[i]), seg.words[i + 1:]
            kind = _kind(cmd, args, [a.lower() for a in args], seg)
            if kind is None and _priv_pipe_shell(seg):
                kind = "pipe_shell"  # `| sudo bash`: 권한 래퍼 뒤의 셸·해석기가 파이프를 받는다
            if kind:
                add(kind, seg.raw)
                continue
        if not vetter.safe(seg):
            add("unvetted", seg.raw)
    if _opaque(original, shell):
        add("unvetted", original)
    if ungrouped is not None and any(op.startswith((">", "&>")) and t.lower() not in _NO_FILE
                                      for seg in _split(command, shell) for op, t in seg.redirects):
        add("unvetted", original)  # 묶음이 있는 명령의 파일 쓰기는 지금처럼 카드
    return found


def outside_paths(command: str, *, shell: str, workspace: str, home: str | None = None) -> list[str]:
    """명령이 건드리는 작업 공간 밖 경로(감사 기록용). 실행 파일 자리와 /dev/null 류는 뺀다."""
    home = home if home is not None else os.path.expanduser("~")
    found: list[str] = []
    for seg in _split(command, shell):
        start = _first_cmd(seg.words)
        for w in [*seg.words[start + 1:], *(t for _, t in seg.redirects)]:
            if _is_option(w) and "=" not in w:
                continue
            value = w.split("=", 1)[1] if _is_option(w) else w
            if not value or value.lower() in ("/dev/null", "nul", "$null"):
                continue
            resolved = resolve_home(value, home=home)  # `$HOME` 같은 홈 표기도 밖으로 센다(기록에는 쓴 대로 남긴다)
            if (is_absolute_like(resolved) or ".." in resolved.replace("\\", "/").split("/")) and inside(resolved, workspace, home=home) is not True:
                if value not in found:
                    found.append(value)
    return found


_GLOB = re.compile(r"[*?\[]")
_RECURSIVE = re.compile(r"-[a-zA-Z]*[rR][a-zA-Z]*|--recursive")
_COUNT_CAP = 1000


def describe_delete_targets(command: str, *, shell: str, workspace: str, home: str | None = None) -> str | None:
    """삭제 카드에 보여 줄 대상 요약("대상 N개: 처음 5개 이름"). 글롭이나 -r이 없으면 None(카드의 명령이 곧 대상).

    계산할 수 없으면(find -delete, git clean, 변수, 작업 공간 밖) "대상 미확인"."""
    from pathlib import Path

    home = home if home is not None else os.path.expanduser("~")
    root = Path(workspace)
    names: list[str] = []
    unknown = False
    interesting = False
    for seg in _split(command, shell):
        seg = _resolved(seg, home)
        i = _first_cmd(seg.words)
        if i >= len(seg.words):
            continue
        cmd, args = _base(seg.words[i]), seg.words[i + 1:]
        if cmd in ("find", "xargs") or (cmd == "git" and _Assessor._git_destroys(seg.words)):
            interesting = unknown = True
            continue
        if cmd not in _DELETE:
            continue
        recursive = any(_RECURSIVE.fullmatch(a) or _PS_RECURSE.fullmatch(a.lower()) for a in args if _is_option(a))
        for target in (a for a in args if not _is_option(a) and a):
            has_glob = bool(_GLOB.search(target))
            if not (has_glob or recursive):
                names.append(target)
                continue
            interesting = True
            rel = _rel(target, workspace) if not has_glob else None
            if "$" in target or "%" in target:
                unknown = True
                continue
            try:
                if has_glob:
                    base = Path(target) if Path(target).is_absolute() else root / target
                    hits = sorted(Path(base.anchor).glob(str(base.relative_to(base.anchor)))) if base.is_absolute() else []
                else:
                    hits = [root / rel] if rel is not None else []
                    if rel is None:
                        unknown = True
                found: list[str] = []
                for hit in hits:
                    if hit.is_dir() and recursive:
                        for sub in hit.rglob("*"):
                            if sub.is_file():
                                found.append(sub.relative_to(root).as_posix() if sub.is_relative_to(root) else str(sub))
                            if len(found) >= _COUNT_CAP:
                                break
                    elif hit.exists():
                        found.append(hit.relative_to(root).as_posix() if hit.is_relative_to(root) else str(hit))
                    if len(found) >= _COUNT_CAP:
                        break
                names.extend(found)
            except (OSError, ValueError):
                unknown = True
    if not interesting:
        return None
    if unknown and not names:
        return "대상 미확인"
    shown = ", ".join(names[:5]) + (" …" if len(names) > 5 else "")
    count = f"{len(names)}개 이상" if len(names) >= _COUNT_CAP else f"{len(names)}개"
    return f"대상 {count}: {shown}" + (" (일부 대상 미확인)" if unknown else "")
