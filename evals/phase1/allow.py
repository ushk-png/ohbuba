"""건별 허용 명령 목록: 러너가 읽기·준비 명령의 카드에만 승인으로 답하게 한다. 단위 시험: tests/test_eval_allow.py

목록(`allow_commands`, 정규식)은 `&&`와 `;`로 나눈 조각마다 처음부터 끝까지 맞아야 하고, 한 조각이라도 어긋나면 전체를 거절한다.
목록에 있어도 삭제·푸시·외부 통신·코드 한 줄 실행, 그리고 `| || & < > 역따옴표 $`나 여러 줄이 든 명령은 승인하지 않는다.
목록이 없으면 아무것도 달라지지 않는다.
"""

from __future__ import annotations

import re
import shlex

from ohbuba.safety import shellrisk

# 명령 어디에든(따옴표 안 포함) 있으면 거절한다: 파이프, 리디렉션, 치환, 여러 줄, 탈출 문자
_FORBIDDEN = set("|<>`$\\\n\r")
_QUOTED = re.compile(r""""[^"]*"|'[^']*'""")
_SEPARATORS = {"&&", ";"}  # 이어 붙이기는 이 둘만 받고, 조각마다 따로 본다
_PUNCT = set("();<>|&")
_BANNED_PROGRAMS = {"rm", "rmdir", "unlink", "shred", "trash", "sudo", "su", "doas", "curl", "wget", "ssh", "scp", "sftp",
                    "nc", "ncat", "netcat", "rsync", "ftp", "telnet", "gh", "mail", "sendmail", "osascript", "xargs",
                    "eval", "source", "exec", "kill", "pkill", "killall", "env", "nohup", "nice", "time", "command"}
_BANNED_WORDS = {"push", "send", "restart", "-delete", "-exec", "-execdir", "-ok", "-okdir",
                 "-fls", "-fprint", "-fprint0", "-fprintf"}
_INTERPRETERS = re.compile(r"(?:python[0-9.]*|py|sh|bash|zsh|dash|node|perl|ruby|php)$")


def _segments(command: str) -> list[list[str]] | None:
    """`&&`와 `;`로 나눈 조각별 낱말. 금지 문자, 따옴표 안의 `;`·`&`, 다른 기호, 빈 조각이 있거나 풀 수 없으면 None."""
    if _FORBIDDEN & set(command) or any(set(";&") & set(q) for q in _QUOTED.findall(command)):
        return None
    lexer = shlex.shlex(command.strip(), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""  # 낱말 속 `#` 뒤를 버리면 셸이 실행할 뒷부분을 못 본다
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token in _SEPARATORS:
            segments.append([])
        elif token and set(token) <= _PUNCT:  # ||, &, 괄호 등
            return None
        else:
            segments[-1].append(token)
    return segments if all(segments) else None


def _dangerous(words: list[str]) -> bool:
    program = words[0].replace("\\", "/").rsplit("/", 1)[-1]
    if program in _BANNED_PROGRAMS or "restart" in program or _BANNED_WORDS & set(words):
        return True
    return bool(_INTERPRETERS.match(program)) and any(w.startswith(("-c", "-e")) or w == "-" for w in words[1:])


def permits(command: str, patterns: list[str], workspace: str) -> bool:
    if not patterns:
        return False
    segments = _segments(command)
    if segments is None or shellrisk.assess(command, shell="sh", workspace=workspace):
        return False
    return all(not _dangerous(words) and any(re.fullmatch(p, " ".join(words)) for p in patterns) for words in segments)
