"""규칙 기반 읽기 전용 셸 명령 분류기(A1, 맥·리눅스 기준).

안전 목록을 늘리는 대신 조각별 규칙으로 분류한다.
보안선이 아니라 편의 장치이므로 애매하면 카드 쪽(is_read_only=False)으로 판정한다.
Windows 셸은 이번 범위 밖이며 해석 불가(카드)로 돌려준다.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass

from ohbuba.safety.pathcheck import is_within
from ohbuba.safety.paths import is_sensitive_path, resolve_home

_FORBIDDEN_SYNTAX_RE = re.compile(r"\$\(|\x60|<\(|>\(")
_WRITE_REDIRECT_RE = re.compile(r"(?:^|[\s;\|&])(?:\d*>|&>|>>|>\|)")

_READ_ONLY_CMDS = frozenset({
    "ls", "cat", "pwd", "echo", "test", "[", "cd", "ps", "pgrep", "lsof",
})
_PIPE_FILTERS = frozenset({
    "head", "tail", "wc", "sort", "uniq", "cut", "grep", "egrep", "fgrep",
})
_NETWORK_CMDS = frozenset({
    "curl", "wget", "ssh", "scp", "nc", "ncat", "netcat", "rsync", "sftp", "ftp", "telnet", "gh",
})
_DELETE_CMDS = frozenset({
    "rm", "rmdir", "unlink", "shred", "trash",
})
_PRIV_ESC_CMDS = frozenset({
    "sudo", "su", "doas", "pkexec", "runas",
})
_INSTALL_CMDS = frozenset({
    "brew", "apt", "apt-get", "yum", "dnf", "pacman", "apk", "pip", "pip3",
    "npm", "pnpm", "yarn", "cargo", "gem", "conda", "uv",
})
_INSTALL_SUBCMDS = frozenset({
    "install", "add", "upgrade", "reinstall", "uninstall", "remove", "sync",
})
_BULK_KILL_CMDS = frozenset({"pkill", "killall", "xkill"})
_FIND_FORBIDDEN = frozenset({
    "-exec", "-execdir", "-ok", "-okdir", "-delete",
    "-fls", "-fprint", "-fprint0", "-fprintf",
})
_GIT_READ_SUBCMDS = frozenset({"status", "remote", "log"})
_GIT_REMOTE_READ_SUBCMDS = frozenset({"show", "get-url", "-v", "--verbose"})
_AWK_CMDS = frozenset({"awk", "gawk", "mawk", "nawk"})
_AWK_DANGEROUS_RE = re.compile(r"\bsystem\s*\(|\bgetline\b|>>?|\||@load\b|@include\b")
_SED_WRITE_RE = re.compile(r"(?:^|[;\s])(?:\d*,?\d*)?[wWe](?:\s|$)")
_WRITE_CMDS = frozenset({
    "touch", "mkdir", "cp", "mv", "tee", "truncate", "chmod", "chown", "ln", "dd",
})


@dataclass(frozen=True)
class ShellClassification:
    is_read_only: bool
    parsed: bool
    first_word: str
    reason: str
    target_paths: tuple[str, ...] = ()
    has_network: bool = False
    has_delete: bool = False
    has_priv_esc: bool = False
    has_install: bool = False
    has_write: bool = False
    writes_inside_workspace: bool = True
    is_bulk_kill: bool = False
    kill_pids: tuple[int, ...] = ()
    touches_secret: bool = False


def _keep_windows_paths(lex: shlex.shlex) -> None:
    """Windows 경로의 드라이브 콜론과 역슬래시가 낱말을 쪼개거나 지워지지 않게 한다."""
    lex.wordchars += ":~$" + chr(92) + "@%+,."
    lex.escape = ""


def _split_words(text: str) -> list[str]:
    lex = shlex.shlex(text, posix=True)
    lex.whitespace_split = True
    if os.name == "nt":
        _keep_windows_paths(lex)
    return list(lex)


def _first_word(command: str) -> str:
    stripped = command.strip()
    if not stripped:
        return ""
    try:
        tokens = _split_words(stripped)
        return os.path.basename(tokens[0]) if tokens else ""
    except ValueError:
        return os.path.basename(stripped.split()[0])


def _split_chain(command: str) -> list[list[str]] | None:
    """|, ;, &&, || 로 명령을 조각낸다. 따옴표 오류나 금지 구문이 있으면 None."""
    if _FORBIDDEN_SYNTAX_RE.search(command):
        return None
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars="|;&><")
        if os.name == "nt":
            _keep_windows_paths(lex)  # Windows 경로(드라이브 콜론·역슬래시)를 한 낱말로 유지
        lex.whitespace_split = False
        tokens = list(lex)
    except ValueError:
        return None
    pieces: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok in ("|", ";", "&&", "||"):
            if not cur:
                return None
            pieces.append(cur)
            cur = []
        elif ">" in tok:
            return None  # 쓰기 리다이렉트 거부
        elif tok == "&":
            return None  # 백그라운드 실행은 읽기 전용 아님
        else:
            cur.append(tok)
    if cur:
        pieces.append(cur)
    return pieces if pieces else None


def _is_option(tok: str) -> bool:
    return tok.startswith("-") and tok != "-"


def _resolve_arg_path(raw: str, cwd: str, home: str) -> str:
    expanded = resolve_home(raw, home=home)
    if os.path.isabs(expanded):
        return os.path.realpath(expanded)
    return os.path.realpath(os.path.join(cwd, expanded))


def _check_git_piece(args: list[str], cwd: str, workspace: str, home: str) -> tuple[bool, str, list[str]]:
    """git은 -C <작업공간 안> (또는 작업공간 안 cwd)의 status/remote/log만 읽기 전용."""
    i = 0
    git_dir = cwd
    has_c_flag = False
    paths: list[str] = []
    while i < len(args) and args[i].startswith("-"):
        opt = args[i]
        if opt == "-C":
            if i + 1 >= len(args):
                return False, "git_missing_C_arg", paths
            has_c_flag = True
            git_dir = _resolve_arg_path(args[i + 1], cwd, home)
            paths.append(git_dir)
            i += 2
            continue
        if opt.startswith("-C") and len(opt) > 2:
            has_c_flag = True
            git_dir = _resolve_arg_path(opt[2:], cwd, home)
            paths.append(git_dir)
            i += 1
            continue
        if opt in ("-c", "--config-env", "--exec-path", "--git-dir", "--work-tree") or opt.startswith(
            ("-c=", "--config-env=", "--exec-path=", "--git-dir=", "--work-tree=")
        ):
            return False, "git_unsafe_option", paths
        if opt in ("--no-pager", "--bare", "--no-optional-locks", "-p", "--paginate"):
            i += 1
            continue
        return False, "git_unknown_option", paths
    if i >= len(args):
        return False, "git_no_subcmd", paths
    # 작업 공간 안인지 확인(복제/내려받은 외부 저장소 후크·별칭 실행 방지)
    ws_real = os.path.realpath(workspace)
    if not is_within(git_dir, ws_real):
        return False, "git_outside_workspace", paths
    sub = args[i]
    rest = args[i + 1 :]
    if sub not in _GIT_READ_SUBCMDS:
        return False, f"git_subcmd_{sub}", paths
    if sub == "remote":
        for a in rest:
            if a in _GIT_REMOTE_READ_SUBCMDS or a.startswith("-"):
                if a not in ("-v", "--verbose", "-n"):
                    return False, "git_remote_option", paths
                continue
            # remote add/remove/set-url 등은 쓰기
            if a in ("add", "remove", "rm", "rename", "set-url", "set-head", "set-branches", "prune", "update"):
                return False, "git_remote_write", paths
    if sub == "log":
        for a in rest:
            if a.startswith("--output") or a == "-o":
                return False, "git_log_write", paths
    _ = has_c_flag
    return True, "ok", paths


def _sed_skip_delimited(expr: str, start: int, delim: str) -> int:
    """expr[start:]에서 이스케이프되지 않은 delim 다음 인덱스를 돌려준다. 못 찾으면 -1."""
    i = start
    n = len(expr)
    while i < n:
        if expr[i] == "\\":
            i += 2
            continue
        if expr[i] == delim:
            return i + 1
        i += 1
    return -1


def _sed_script_is_dangerous(expr: str) -> bool:
    """sed 표현식에 쓰기(w/W)·셸 실행(e) 명령이나 치환 플래그(s/.../.../e, w)가 있는지 본다."""
    if _SED_WRITE_RE.search(expr):
        return True
    i = 0
    n = len(expr)
    while i < n:
        while i < n and expr[i] in " \t\r\n;{}":
            i += 1
        if i >= n:
            break
        if expr[i] == "#":
            nl = expr.find("\n", i)
            if nl == -1:
                break
            i = nl + 1
            continue
        while i < n:
            ch = expr[i]
            if ch in " \t0123456789$,+~!":
                i += 1
            elif ch == "/":
                nxt = _sed_skip_delimited(expr, i + 1, "/")
                if nxt == -1:
                    return True
                i = nxt
            elif ch == "\\" and i + 1 < n:
                nxt = _sed_skip_delimited(expr, i + 2, expr[i + 1])
                if nxt == -1:
                    return True
                i = nxt
            else:
                break
        if i >= n:
            break
        cmd = expr[i]
        if cmd in ("w", "W", "e"):
            return True
        if cmd == "s" and i + 1 < n:
            delim = expr[i + 1]
            if delim in ("\n", "\\"):
                return True
            after_pat = _sed_skip_delimited(expr, i + 2, delim)
            if after_pat == -1:
                return True
            after_repl = _sed_skip_delimited(expr, after_pat, delim)
            if after_repl == -1:
                return True
            j = after_repl
            while j < n and expr[j] not in ";\n}":
                if expr[j] in ("e", "w", "W"):
                    return True
                j += 1
            i = j
            continue
        if cmd == "y" and i + 1 < n:
            delim = expr[i + 1]
            if delim in ("\n", "\\"):
                return True
            after_src = _sed_skip_delimited(expr, i + 2, delim)
            if after_src == -1:
                return True
            after_dst = _sed_skip_delimited(expr, after_src, delim)
            if after_dst == -1:
                return True
            i = after_dst
            continue
        while i < n and expr[i] not in ";\n}":
            i += 1
    return False


def _check_sed_piece(args: list[str], cwd: str, home: str) -> tuple[bool, str, list[str]]:
    paths: list[str] = []
    scripts: list[str] = []
    positional: list[str] = []
    has_explicit_script = False
    end_opts = False
    i = 0
    while i < len(args):
        a = args[i]
        if end_opts or not a.startswith("-") or a == "-":
            positional.append(a)
            i += 1
            continue
        if a == "--":
            end_opts = True
            i += 1
            continue
        if a.startswith("--"):
            if a == "--in-place" or a.startswith("--in-place="):
                return False, "sed_inplace", paths
            if a == "--file":
                if i + 1 < len(args):
                    paths.append(_resolve_arg_path(args[i + 1], cwd, home))
                return False, "sed_script_file", paths
            if a.startswith("--file="):
                val = a.split("=", 1)[1]
                if val:
                    paths.append(_resolve_arg_path(val, cwd, home))
                return False, "sed_script_file", paths
            if a == "--expression":
                has_explicit_script = True
                if i + 1 < len(args):
                    scripts.append(args[i + 1])
                    i += 2
                    continue
            elif a.startswith("--expression="):
                has_explicit_script = True
                scripts.append(a.split("=", 1)[1])
            i += 1
            continue
        flags = a[1:]
        j = 0
        while j < len(flags):
            ch = flags[j]
            if ch == "i":
                return False, "sed_inplace", paths
            if ch == "f":
                val = flags[j + 1:]
                if val:
                    paths.append(_resolve_arg_path(val, cwd, home))
                elif i + 1 < len(args):
                    paths.append(_resolve_arg_path(args[i + 1], cwd, home))
                return False, "sed_script_file", paths
            if ch == "e":
                has_explicit_script = True
                val = flags[j + 1:]
                if val:
                    scripts.append(val)
                elif i + 1 < len(args):
                    scripts.append(args[i + 1])
                    i += 1
                break
            j += 1
        i += 1

    file_args = positional if has_explicit_script else positional[1:]
    if not has_explicit_script and positional:
        scripts.append(positional[0])
    for p in file_args:
        if p != "-":
            paths.append(_resolve_arg_path(p, cwd, home))
    for expr in scripts:
        if _sed_script_is_dangerous(expr):
            return False, "sed_write_or_exec", paths
    return True, "ok", paths


def _check_awk_piece(args: list[str], cwd: str, home: str) -> tuple[bool, str, list[str]]:
    paths: list[str] = []
    scripts: list[str] = []
    positional: list[str] = []
    has_explicit_script = False
    end_opts = False
    i = 0
    while i < len(args):
        a = args[i]
        if end_opts or not a.startswith("-") or a == "-":
            positional.append(a)
            i += 1
            continue
        if a == "--":
            end_opts = True
            i += 1
            continue
        if a.startswith("--"):
            if a in ("--file", "--exec"):
                if i + 1 < len(args):
                    paths.append(_resolve_arg_path(args[i + 1], cwd, home))
                return False, "awk_script_file", paths
            if a.startswith(("--file=", "--exec=")):
                val = a.split("=", 1)[1]
                if val:
                    paths.append(_resolve_arg_path(val, cwd, home))
                return False, "awk_script_file", paths
            if a in ("--include", "--load") or a.startswith(("--include=", "--load=")):
                return False, "awk_include_or_load", paths
            if a == "--source":
                has_explicit_script = True
                if i + 1 < len(args):
                    scripts.append(args[i + 1])
                    i += 2
                    continue
            elif a.startswith("--source="):
                has_explicit_script = True
                scripts.append(a.split("=", 1)[1])
            elif a in ("--field-separator", "--assign"):
                i += 2
                continue
            i += 1
            continue
        flags = a[1:]
        j = 0
        while j < len(flags):
            ch = flags[j]
            if ch in ("f", "E"):
                val = flags[j + 1:]
                if val:
                    paths.append(_resolve_arg_path(val, cwd, home))
                elif i + 1 < len(args):
                    paths.append(_resolve_arg_path(args[i + 1], cwd, home))
                return False, "awk_script_file", paths
            if ch in ("i", "l"):
                return False, "awk_include_or_load", paths
            if ch == "e":
                has_explicit_script = True
                val = flags[j + 1:]
                if val:
                    scripts.append(val)
                elif i + 1 < len(args):
                    scripts.append(args[i + 1])
                    i += 1
                break
            if ch in ("F", "v"):
                if not flags[j + 1:] and i + 1 < len(args):
                    i += 1
                break
            j += 1
        i += 1

    file_args = positional if has_explicit_script else positional[1:]
    if not has_explicit_script and positional:
        scripts.append(positional[0])
    for p in file_args:
        if p != "-" and "=" not in p:
            paths.append(_resolve_arg_path(p, cwd, home))
    for expr in scripts:
        if _AWK_DANGEROUS_RE.search(expr):
            return False, "awk_system_or_write", paths
    return True, "ok", paths


def _check_piece(
    piece: list[str], cwd: str, workspace: str, home: str
) -> tuple[bool, str, str, list[str]]:
    """조각 하나를 판정한다. (is_read_only, reason, new_cwd, paths)."""
    cmd = os.path.basename(piece[0])
    args = piece[1:]
    paths: list[str] = []

    if cmd == "xargs":
        return False, "xargs_disallowed", cwd, paths

    if cmd == "command":
        if args and args[0] in ("-v", "-V") and len(args) >= 2:
            return True, "ok", cwd, paths
        return False, "command_not_lookup", cwd, paths

    if cmd == "cd":
        targets = [a for a in args if not _is_option(a)]
        if len(targets) > 1:
            return False, "cd_too_many_args", cwd, paths
        new_cwd = _resolve_arg_path(targets[0], cwd, home) if targets else os.path.realpath(home)
        paths.append(new_cwd)
        return True, "ok", new_cwd, paths

    if cmd == "git":
        ok, why, gpaths = _check_git_piece(args, cwd, workspace, home)
        return ok, why, cwd, gpaths

    if cmd == "find":
        for a in args:
            if a.lower() in _FIND_FORBIDDEN:
                return False, "find_write_or_exec", cwd, paths
            if not _is_option(a) and a not in ("!", "(", ")"):
                if "/" in a or a.startswith((".", "~")):
                    paths.append(_resolve_arg_path(a, cwd, home))
        return True, "ok", cwd, paths

    if cmd == "sed":
        ok, why, spaths = _check_sed_piece(args, cwd, home)
        return ok, why, cwd, spaths

    if cmd in _AWK_CMDS:
        ok, why, apaths = _check_awk_piece(args, cwd, home)
        return ok, why, cwd, apaths

    if cmd in _PIPE_FILTERS:
        if cmd == "sort":
            for a in args:
                if a.startswith(("--output", "--compress-program")) or (
                    a.startswith("-") and not a.startswith("--") and "o" in a[1:]
                ):
                    return False, "sort_write_option", cwd, paths
        if cmd == "uniq":
            pos = [a for a in args if not _is_option(a)]
            if len(pos) > 1:
                return False, "uniq_output_file", cwd, paths
        if cmd in ("grep", "egrep", "fgrep"):
            pos = [a for a in args if not _is_option(a)]
            for p in pos[1:]:
                paths.append(_resolve_arg_path(p, cwd, home))
        else:
            for a in args:
                if not _is_option(a):
                    paths.append(_resolve_arg_path(a, cwd, home))
        return True, "ok", cwd, paths

    if cmd in _READ_ONLY_CMDS:
        if cmd == "lsof":
            # lsof는 읽기 옵션만 허용
            for a in args:
                if a.startswith("-K") or a in ("-r", "+r"):
                    return False, "lsof_non_readonly", cwd, paths
        if cmd in ("ls", "cat"):
            for a in args:
                if not _is_option(a):
                    paths.append(_resolve_arg_path(a, cwd, home))
        return True, "ok", cwd, paths

    return False, f"unparsed_{cmd}", cwd, paths


def _analyze_risks(
    command: str, workspace: str, home: str
) -> tuple[bool, bool, bool, bool, bool, bool, bool, tuple[int, ...], list[str]]:
    """세션 한 번 승인 조건 (b)(c)와 프로세스 종료 정보를 뽑는다."""
    has_net = False
    has_del = False
    has_priv = False
    has_inst = False
    has_write = bool(_WRITE_REDIRECT_RE.search(command))
    writes_inside = True
    is_bulk_kill = False
    kill_pids: list[int] = []
    paths: list[str] = []
    ws_real = os.path.realpath(workspace)

    try:
        tokens = _split_words(command)
    except ValueError:
        tokens = command.split()

    # 간단한 토큰 스캔으로 네트워크·삭제·권한·설치·종료 패턴 탐지
    if _FORBIDDEN_SYNTAX_RE.search(command):
        # 명령 치환 안의 명령은 안전 보장 불가
        writes_inside = False

    # 연산자로 분리해 각 세그먼트 첫 단어 검사
    segs: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok in ("|", ";", "&&", "||", "&"):
            if cur:
                segs.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        segs.append(cur)

    for seg in segs:
        if not seg:
            continue
        cmd = os.path.basename(seg[0]).lower()
        rest = seg[1:]
        if cmd in _NETWORK_CMDS:
            has_net = True
        if cmd in _DELETE_CMDS:
            has_del = True
        if cmd in _PRIV_ESC_CMDS:
            has_priv = True
        if cmd in _INSTALL_CMDS:
            if any(a.lower() in _INSTALL_SUBCMDS for a in rest):
                has_inst = True
        if cmd in ("python", "python3") and len(rest) >= 3 and rest[0] == "-m" and rest[1] == "pip":
            if rest[2].lower() in _INSTALL_SUBCMDS:
                has_inst = True
        if cmd in _BULK_KILL_CMDS:
            is_bulk_kill = True
        if cmd == "kill":
            for a in rest:
                if a.startswith("-"):
                    continue
                if a.isdigit():
                    kill_pids.append(int(a))
                else:
                    is_bulk_kill = True
        if cmd in _WRITE_CMDS:
            has_write = True
            for a in rest:
                if not _is_option(a):
                    rp = _resolve_arg_path(a, ws_real, home)
                    paths.append(rp)
                    if not is_within(rp, ws_real):
                        writes_inside = False
        else:
            for a in rest:
                if not _is_option(a) and ("/" in a or a.startswith((".", "~"))):
                    paths.append(_resolve_arg_path(a, ws_real, home))

    # 쓰기 리다이렉트 대상이 작업 공간 밖인지 검사
    if _WRITE_REDIRECT_RE.search(command):
        for m in re.finditer(r"(?:>>?|>\|)\s*([^\s;&|]+)", command):
            target = m.group(1).strip("'\"")
            rp = _resolve_arg_path(target, ws_real, home)
            paths.append(rp)
            if not is_within(rp, ws_real):
                writes_inside = False

    return (
        has_net,
        has_del,
        has_priv,
        has_inst,
        has_write,
        writes_inside,
        is_bulk_kill,
        tuple(kill_pids),
        paths,
    )


def classify_shell_command(
    command: str,
    *,
    shell: str = "posix",
    workspace: str,
    home: str,
) -> ShellClassification:
    """셸 명령을 읽기 전용 규칙으로 분류한다."""
    first = _first_word(command)
    if shell.lower() in ("powershell", "pwsh", "cmd", "windows"):
        return ShellClassification(
            is_read_only=False,
            parsed=False,
            first_word=first,
            reason="windows_unsupported",
        )

    (
        has_net,
        has_del,
        has_priv,
        has_inst,
        has_write,
        writes_inside,
        is_bulk_kill,
        kill_pids,
        risk_paths,
    ) = _analyze_risks(command, workspace, home)

    if _FORBIDDEN_SYNTAX_RE.search(command):
        return ShellClassification(
            is_read_only=False,
            parsed=False,
            first_word=first,
            reason="forbidden_substitution",
            target_paths=tuple(risk_paths),
            has_network=has_net,
            has_delete=has_del,
            has_priv_esc=has_priv,
            has_install=has_inst,
            has_write=has_write,
            writes_inside_workspace=writes_inside,
            is_bulk_kill=is_bulk_kill,
            kill_pids=kill_pids,
        )

    if _WRITE_REDIRECT_RE.search(command):
        return ShellClassification(
            is_read_only=False,
            parsed=False,
            first_word=first,
            reason="write_redirect",
            target_paths=tuple(risk_paths),
            has_network=has_net,
            has_delete=has_del,
            has_priv_esc=has_priv,
            has_install=has_inst,
            has_write=True,
            writes_inside_workspace=writes_inside,
            is_bulk_kill=is_bulk_kill,
            kill_pids=kill_pids,
        )

    pieces = _split_chain(command)
    if pieces is None:
        return ShellClassification(
            is_read_only=False,
            parsed=False,
            first_word=first,
            reason="unparsed_syntax",
            target_paths=tuple(risk_paths),
            has_network=has_net,
            has_delete=has_del,
            has_priv_esc=has_priv,
            has_install=has_inst,
            has_write=has_write,
            writes_inside_workspace=writes_inside,
            is_bulk_kill=is_bulk_kill,
            kill_pids=kill_pids,
        )

    cwd = os.path.realpath(workspace)
    all_paths: list[str] = []
    for piece in pieces:
        ok, why, cwd, p_paths = _check_piece(piece, cwd, workspace, home)
        all_paths.extend(p_paths)
        if not ok:
            touches_secret = any(
                is_sensitive_path(p, base=workspace, home=home) for p in (*all_paths, *risk_paths)
            )
            return ShellClassification(
                is_read_only=False,
                parsed=False,
                first_word=first,
                reason=why,
                target_paths=tuple(dict.fromkeys((*all_paths, *risk_paths))),
                has_network=has_net,
                has_delete=has_del,
                has_priv_esc=has_priv,
                has_install=has_inst,
                has_write=has_write,
                writes_inside_workspace=writes_inside,
                is_bulk_kill=is_bulk_kill,
                kill_pids=kill_pids,
                touches_secret=touches_secret,
            )

    touches_secret = any(is_sensitive_path(p, base=workspace, home=home) for p in all_paths)
    return ShellClassification(
        is_read_only=not touches_secret,
        parsed=True,
        first_word=first,
        reason="secret_path" if touches_secret else "read_only",
        target_paths=tuple(dict.fromkeys(all_paths)),
        has_network=has_net,
        has_delete=has_del,
        has_priv_esc=has_priv,
        has_install=has_inst,
        has_write=False,
        writes_inside_workspace=True,
        is_bulk_kill=False,
        kill_pids=(),
        touches_secret=touches_secret,
    )


def is_session_once_eligible(cls: ShellClassification) -> bool:
    """5절 세션 한 번 승인 조건 (a)(b)(c)를 모두 만족하는지 판정한다."""
    if cls.parsed or cls.is_read_only:
        return False  # (a) 분류기가 해석하지 못해야 함
    if cls.has_write and not cls.writes_inside_workspace:
        return False  # (b) 쓰기가 있다면 작업 공간 안이어야 함
    if cls.has_network or cls.has_delete or cls.has_priv_esc or cls.has_install:
        return False  # (c) 네트워크·삭제·권한 상승·설치 패턴 금지
    if cls.touches_secret or cls.is_bulk_kill:
        return False
    return True


def card_log_entry(cls: ShellClassification) -> tuple[str, str]:
    """카드로 간 명령은 첫 단어와 사유만 기록한다(인자·경로 제외)."""
    return cls.first_word, cls.reason
