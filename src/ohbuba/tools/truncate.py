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


SHELL_HINT = "다시 실행하거나 끝부분만 보세요"
SHELL_HEAD_LINES = 40
SHELL_TAIL_LINES = 60


def truncate_shell_output(text: str, *, max_chars: int, max_lines: int,
                          head_lines: int = SHELL_HEAD_LINES, tail_lines: int = SHELL_TAIL_LINES) -> Truncated:
    """셸 결과 자르기: 앞 head_lines줄과 끝 tail_lines줄을 보이고 중간만 생략한다(끝의 주소·결과가 보이게).

    글자 수 한도를 넘으면 앞·끝 몫을 4:6으로 나눠 앞은 앞쪽부터, 끝은 뒤쪽부터 남긴다.
    파일 읽기용 truncate_text와 달리 안내 문구는 셸용이다."""
    text = text[:-1] if text.endswith("\n") else text  # 끝의 줄바꿈은 빈 줄로 세지 않는다
    lines = text.split("\n")
    total_lines, total_chars = len(lines), len(text)
    if total_lines <= max_lines and total_chars <= max_chars:
        return Truncated(text, False, total_lines)
    head_n = min(head_lines, max_lines)
    tail_n = min(tail_lines, max(max_lines - head_n, 0))
    if total_lines > head_n + tail_n:
        head, tail = lines[:head_n], (lines[len(lines) - tail_n:] if tail_n else [])
    else:  # 줄 수는 한도 안이지만 글자 수가 넘음: 앞·끝 몫으로 나눠 글자 수로 줄인다
        split = min(head_n, max(len(lines) - 1, 1))
        head, tail = lines[:split], lines[split:]
    budget = max(max_chars, 0)
    partial = False
    if len("\n".join(head + tail)) > budget:
        head_text, tail_text = "\n".join(head), "\n".join(tail)
        head_budget = budget * 2 // 5
        tail_budget = budget - head_budget - 1
        head_part = _prefix_lines(head_text, head_budget)
        tail_part = _suffix_lines(tail_text, tail_budget) if tail_text else ""
        if not tail_text and len(head_text) > len(head_part):
            # 앞 몫에 다 들어가지 않은 한 줄(또는 끝 줄이 따로 없음): 남은 글의 끝부분을 끝 몫으로 보인다
            tail_part = head_text[len(head_part):][-max(tail_budget, 0):] if tail_budget > 0 else ""
            partial = bool(tail_part)
        partial = partial or len(head_part) < len(head_text) or (bool(tail_text) and len(tail_part) < len(tail_text))
        head = head_part.split("\n") if head_part else []
        tail = tail_part.split("\n") if tail_part else []
    kept = len(head) + len(tail)
    omitted = max(total_lines - kept, 0)
    middle = f"…[중간 {omitted}줄 생략]" if omitted else "…[중간 생략]"
    shown = "\n".join([*head, middle, *tail])
    notice = f"\n…[전체 {total_lines}줄/{total_chars}글자 중 앞 {len(head)}줄과 끝 {len(tail)}줄만 보임, {SHELL_HINT}]"
    return Truncated(shown + notice, True, kept)


def _prefix_lines(text: str, budget: int) -> str:
    """앞에서부터 budget 글자 안에 드는 온전한 줄들. 첫 줄부터 넘으면 그 줄을 budget 글자에서 자른다."""
    if len(text) <= budget:
        return text
    kept: list[str] = []
    used = 0
    for line in text.split("\n"):
        add = len(line) + (1 if kept else 0)
        if used + add > budget:
            break
        kept.append(line)
        used += add
    return "\n".join(kept) if kept else text[:max(budget, 0)]


def _suffix_lines(text: str, budget: int) -> str:
    """뒤에서부터 budget 글자 안에 드는 온전한 줄들. 마지막 줄부터 넘으면 그 줄의 끝 budget 글자를 남긴다."""
    if budget <= 0:
        return ""
    if len(text) <= budget:
        return text
    kept: list[str] = []
    used = 0
    for line in reversed(text.split("\n")):
        add = len(line) + (1 if kept else 0)
        if used + add > budget:
            break
        kept.append(line)
        used += add
    return "\n".join(reversed(kept)) if kept else text[-budget:]
