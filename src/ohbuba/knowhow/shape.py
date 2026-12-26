"""오류 모양: 같은 함정에 다시 걸렸는지 비교하는 값(경로·숫자·해시·긴 따옴표 값은 가린다).

셸은 (프로그램, 종료 코드, 마지막 오류 줄), 그 밖의 도구는 오류 첫 줄의 종류를 본다. 시험 명령의 실패는 함정이 아니라 세지 않는다.
"""

from __future__ import annotations

import hashlib
import re

_TEST = re.compile(r"\b(pytest|unittest|jest|vitest|tox|nox)\b|\b(npm|yarn|pnpm|cargo|go|make)\s+(run\s+)?test\b")
_SKIP_WORD = re.compile(r"^(\w+=.*|cd|sudo|env|time)$")
_ERROR_LINE = re.compile(r"(?i)error|not found|no such|denied|cannot|can't|failed|fatal|오류|없|실패|못")
_NOISE_LINE = re.compile(r"^(…\[|종료 대기)|complete log of this run")
_EXIT = re.compile(r"^종료 코드 (-?\d+)")


def program(command: str) -> str:
    for part in re.split(r"&&|\|\||;|\n", command):
        words = part.split()
        if not words or words[0] == "cd":
            continue
        for word in words:
            if not _SKIP_WORD.match(word):
                return word.replace("\\", "/").rsplit("/", 1)[-1]
    return ""


def mask(line: str) -> str:
    # 따옴표 안이 짧은 이름(모듈·명령 이름)이면 남긴다. 다른 모듈이 없는 오류를 한 모양으로 묶지 않기 위해서다
    line = re.sub(r"(['\"`])(.*?)\1",
                  lambda m: m[2] if re.fullmatch(r"(?![0-9a-f]{7,}$)[A-Za-z_][\w.-]{0,30}", m[2]) else "Q", line)
    line = re.sub(r"(~|[A-Za-z]:)?[\w.-]*[/\\][^\s:'\"]*", "P", line)
    line = re.sub(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", "H", line)
    line = re.sub(r"\b(0x[0-9a-fA-F]+|(?=[a-f]*\d)[0-9a-f]{7,})\b", "H", line)
    line = re.sub(r"(?<![A-Za-z])\d+", "N", line)
    return " ".join(line.split())[:200]


def error_shape(tool: str, command: str, detail: str) -> tuple[str, str, str] | None:
    """(프로그램, 종료 코드, 가린 오류 줄). 셸이 아니면 프로그램은 빈 값, 코드는 "-". 비교할 것이 없으면 None."""
    lines = [x.strip() for x in (detail or "").splitlines() if x.strip()]
    if not lines:
        return None
    if tool == "shell_run":
        if _TEST.search(command):
            return None
        code = _EXIT.match(lines[0])
        if not code:
            return program(command), "-", mask(lines[0])
        body = [x for x in lines[1:] if not _NOISE_LINE.search(x)]
        if not body:
            return None
        picked = next((x for x in reversed(body) if _ERROR_LINE.search(x)), body[-1])
        return program(command), code[1], mask(picked)
    return "", "-", mask(lines[0].split("—", 1)[-1].split(":", 1)[0])


def digest(shape: tuple[str, str, str]) -> str:
    """저장·비교용 해시. 출력에서 나온 글자는 저장하지 않는다."""
    return hashlib.sha256("|".join(shape).encode("utf-8")).hexdigest()
