"""모델 답 글의 연속 반복 출력 보호(2F-6b G1).

같은 문장(공백 정리 뒤 12자 이상)이 바로 이어 3번 나오면 첫 사본까지만 남긴다. 좁은 보호 장치라 코드 블록,
들여쓴 코드, 표와 목록 줄은 보지 않는다. 문장은 줄바꿈과 `. ? !`(뒤에 영문·숫자가 바로 붙으면 제외)에서 나눈다."""

from __future__ import annotations

import re

NOTE = "(같은 문장이 반복되어 출력을 멈췄습니다)"
MIN_CHARS = 12
TIMES = 3

_END = re.compile(r"[.?!。？！]+(?![0-9A-Za-z.?!。？！])")
_SKIP_LINE = re.compile(r"^(?: {4}|\t)|^\s*(?:\||[-*+]\s|\d+[.)]\s)")


def was_cut(text: str) -> bool:
    """cut_repeats가 이 답을 잘랐는가(알림 줄이 끝에 붙어 있다)."""
    return text.rstrip().endswith(NOTE)


def cut_repeats(text: str) -> str:
    """반복이 없으면 글을 그대로, 있으면 첫 사본까지와 알림 한 줄을 돌려준다."""
    previous, count, first_end = "", 0, 0
    offset, fenced = 0, False
    for line in text.splitlines(keepends=True):
        start, offset = offset, offset + len(line)
        fence = line.lstrip().startswith("```")
        fenced ^= fence
        if fence or fenced or _SKIP_LINE.match(line):
            previous, count = "", 0  # 사이에 다른 것이 있으면 이어진 반복이 아니다
            continue
        ends = [m.end() for m in _END.finditer(line)]
        begin = 0
        for end in [*ends, len(line)]:
            sentence = " ".join(line[begin:end].split())
            begin = end
            if not sentence:
                continue
            if sentence == previous and len(sentence) >= MIN_CHARS:
                count += 1
                if count >= TIMES:
                    return f"{text[:first_end].rstrip()}\n\n{NOTE}"
            else:
                previous, count, first_end = sentence, 1, start + end
    return text
