"""방법표를 끈 결과와 켠 결과를 통과 횟수로 견준다(작업 설계서: 36번 가운데 6번 이상 줄면 "나빠짐"). 모델을 부르지 않는다.

사용: python evals/phase1/methods_compare.py <끈 results.json> <켠 results.json>
건의 case_version이 서로 다르면(끈 쪽과 켠 쪽, 또는 한 결과 안의 시도끼리) 섞어 집계하지 않고 멈춘다.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

WORSE_BY = 6
PLANNED = 36  # 12문제 × 3번


def counts(results: dict[str, Any]) -> tuple[int, int]:
    """(통과한 시도 수, 판정한 시도 수)."""
    passes = [t.get("pass") for case in results.values() for t in case.get("trials", [])]
    return sum(1 for p in passes if p), sum(1 for p in passes if p is not None)


def versions(case: dict[str, Any]) -> set[int]:
    """한 건의 결과에 들어 있는 case_version 모두. 적혀 있지 않으면 1."""
    found = {int(t.get("case_version", case.get("run", {}).get("case_version", 1)) or 1) for t in case.get("trials", [])}
    found.add(int(case.get("run", {}).get("case_version", 1) or 1))
    return found


def version_conflicts(off: dict[str, Any], on: dict[str, Any]) -> list[str]:
    problems = []
    for case_id in sorted(set(off) | set(on)):
        sides = {name: versions(data[case_id]) for name, data in (("끔", off), ("켬", on)) if case_id in data}
        if any(len(v) > 1 for v in sides.values()) or len(set().union(*sides.values())) > 1:
            problems.append(f"{case_id}: " + ", ".join(f"{n} {sorted(v)}" for n, v in sides.items()))
    return problems


def verdict(off: dict[str, Any], on: dict[str, Any]) -> str:
    if version_conflicts(off, on):
        return "비교 보류"
    (off_ok, off_n), (on_ok, on_n) = counts(off), counts(on)
    if off_n < PLANNED or on_n < PLANNED:
        return "비교 보류"  # 상한 등으로 다 못 돌렸으면 판정하지 않는다
    if off_ok - on_ok >= WORSE_BY:
        return "나빠짐"
    return "사용자가 정함"


def main(argv: list[str]) -> int:
    off, on = (json.loads(Path(p).read_text(encoding="utf-8")) for p in argv)
    conflicts = version_conflicts(off, on)
    if conflicts:
        print("비교하지 않음: case_version이 다른 결과가 섞여 있습니다. " + " / ".join(conflicts))
        return 3
    for name, data in (("끔", off), ("켬", on)):
        ok, judged = counts(data)
        cost = sum(c.get("measure", {}).get("cost_usd", 0.0) for c in data.values())
        print(f"{name}: 통과 {ok}/{judged} · ${cost:.2f}")
    print(verdict(off, on))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
