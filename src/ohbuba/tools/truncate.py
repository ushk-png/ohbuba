"""긴 도구 결과 자르기. 대화에 넣기 전에 앞부분만 남기고 안내를 붙인다."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Truncated:
    text: str
    truncated: bool
    kept_lines: int  # 안내 문구를 뺀, 남은 줄 수


def truncate_text(text: str, *, max_chars: int, max_lines: int,
                  hint: str = "범위를 지정해 다시 읽을 것") -> Truncated:
    lines = text.split("\n")
    total_lines, total_chars = len(lines), len(text)
    if total_lines <= max_lines and total_chars <= max_chars:
        return Truncated(text, False, total_lines)
    kept: list[str] = []
    chars = 0
    for line in lines:
        if len(kept) >= max_lines:
            break
        add = len(line) + (1 if kept else 0)
        if chars + add > max_chars:
            if not kept:  # 첫 줄 하나가 한도보다 길면 그 줄을 자른다
                kept.append(line[:max_chars])
                chars = max_chars
            break
        kept.append(line)
        chars += add
    shown = "\n".join(kept)
    notice = f"\n…[전체 {total_lines}줄/{total_chars}글자 중 처음 {len(kept)}줄/{len(shown)}글자만 보임, {hint}]"
    return Truncated(shown + notice, True, len(kept))
