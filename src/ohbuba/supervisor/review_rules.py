"""설계서 6단계의 판정(순수 계산): 감독관 답에서 확인된 값만 뽑기, 코드가 확인한 부족.

주 모델에게는 감독관이 쓴 문장을 보내지 않는다. 요구사항·항목 번호, 원문 인용, 파일, 도구 이름 가운데 코드가 실제로 있다고
확인한 것만 코드의 고정 문장에 끼운다. 확신도는 읽지 않는다.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from typing import Any

from ohbuba.supervisor.plan_check import find_quote

MAX_QUOTE = 80
MAX_AUTO_REINFORCE = 2  # 실행당 자동 보강 횟수(항목당 1번)
_FIELD = re.compile(r"(?:^|\|)\s*(원문|파일|도구|요구사항)\s*[=:]\s*([^|\n]+)", re.M)


def without_fields(text: str) -> str:
    """사용자에게 보일 문장에서 확인용 필드(`원문=` 등)를 뗀다."""
    return re.split(r"(?:원문|파일|도구|요구사항)\s*=", text or "", maxsplit=1)[0].strip(" |")


def concrete(answer: str, *, request: str, file_ok: Callable[[str], bool], tools: Collection[str],
             numbers: Collection[int] = ()) -> list[str]:
    """답에 적힌 원문·파일·도구·요구사항 번호 가운데 확인된 것만, 고정 틀의 조각으로."""
    out: list[str] = []
    for kind, raw in _FIELD.findall(answer or ""):
        value = raw.strip().strip("\"'“”`[] ")
        if not value:
            continue
        if kind == "원문":
            found = find_quote(value, request)
            if found:
                out.append(f"원문 “{' '.join(found.split())[:MAX_QUOTE]}”")
        elif kind == "파일":
            if file_ok(value):
                out.append(f"파일 {value}")
        elif kind == "도구":
            if value in tools:
                out.append(f"도구 {value}")
        elif value.isdigit() and int(value) in numbers:
            out.append(f"요구사항 {int(value)}번")
    return list(dict.fromkeys(out))


def shortages(*, last_edit_seq: int, last_test_fail_seq: int, last_test_ok_seq: int, open_numbers: Sequence[int],
              done: Collection[str], used: int) -> list[tuple[str, str]]:
    """코드가 확인한 부족 → [(열쇠, 주 모델에 줄 글)]. 항목(열쇠)마다 1번, 실행당 MAX_AUTO_REINFORCE번.

    감독관의 의견은 여기에 들어오지 않는다: 마지막 수정 뒤의 시험 실패와 상태를 적지 않은 요구사항만 본다."""
    if used >= MAX_AUTO_REINFORCE:
        return []
    found: list[tuple[str, str]] = []
    if last_edit_seq and last_test_fail_seq > max(last_edit_seq, last_test_ok_seq) and "test" not in done:
        found.append(("test", "마지막 수정 뒤의 시험이 실패했습니다. 그 실패만 고치고 시험을 다시 돌리세요. 고칠 수 없으면 "
                              "실패를 답에 분명히 적으세요."))
    numbers = [n for n in open_numbers if f"req{n}" not in done]
    if numbers:
        listed = ", ".join(map(str, numbers))
        found.append((",".join(f"req{n}" for n in numbers),
                      f"요구사항 {listed}번이 아직 끝나지 않았습니다. 그 항목만 마저 하고, 못 하면 이유를 답에 적으세요."))
    return found[:1] if found else []


def item_lines(items: Sequence[Any]) -> str:
    """완료 검토에 보내는 항목과 완료 조건(데이터)."""
    return "\n".join(f"- 항목 {i.no}: {i.goal[:150]} · 완료 조건: {i.done_when[:150]}" for i in items if i.done_when)
