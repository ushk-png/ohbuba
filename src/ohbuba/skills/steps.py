"""스킬의 필수 단계(`must`) 확인. 모델은 답 끝에 단계마다 `[스킬 #번호] 했음: …` 또는 `뺌: 이유`를 적는다.

코드는 줄이 빠졌는지만 센다(모델 호출 없음). 적은 내용이 사실인지는 확인하지 않는다."""

from __future__ import annotations

import re

LINE = "[{name} #{number}]"


def block(name: str, must: tuple[str, ...]) -> str:
    """스킬 본문 끝에 코드가 붙이는 글. must가 없으면 빈 글."""
    if not must:
        return ""
    lines = ["--- 필수 단계 ---",
             "최종 답 끝에 단계마다 한 줄씩 `표시 했음: 한 일` 또는 `표시 뺌: 이유`를 적으세요. 빠진 줄이 있으면 답이 되돌아옵니다."]
    lines += [f"{LINE.format(name=name, number=i)} {step}" for i, step in enumerate(must, 1)]
    return "\n".join(lines)


def missing(answer: str, required: dict[str, tuple[str, ...]]) -> list[tuple[str, str]]:
    """답에 보고 줄이 없는 (표시, 단계). "뺌"은 이유가 있어야 보고로 친다."""
    out = []
    for name, must in required.items():
        for number, step in enumerate(must, 1):
            mark = LINE.format(name=name, number=number)
            if not re.search(re.escape(mark) + r"[*`\s:\-]*(?:했음|뺌[*`\s:\-—(]*[^\s*`:\-—()])", answer):
                out.append((mark, step))
    return out
