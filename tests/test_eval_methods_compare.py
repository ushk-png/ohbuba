"""evals/phase1/methods_compare.py: 방법표 비교 판정(모델 호출 없음)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals" / "phase1"))

import methods_compare  # noqa: E402


def results(passed: int, total: int = 36) -> dict:
    trials = [{"pass": n < passed} for n in range(total)]
    return {"A1": {"trials": trials, "measure": {"cost_usd": 1.0}}}


@pytest.mark.parametrize("off,on,expected", [
    (results(30), results(24), "나빠짐"),
    (results(30), results(25), "사용자가 정함"),
    (results(30), results(33), "사용자가 정함"),
    (results(30), results(20, 30), "비교 보류"),
])
def test_verdict(off, on, expected):
    assert methods_compare.verdict(off, on) == expected
