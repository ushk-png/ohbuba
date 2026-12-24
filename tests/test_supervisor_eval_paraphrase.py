"""2F-39 3.2의 덮임 검사 함수. 모델을 호출하지 않는다."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_DIR = Path(__file__).parents[1] / "scripts" / "supervisor_eval"
sys.path.insert(0, str(_DIR))
try:
    _SPEC = importlib.util.spec_from_file_location("supervisor_eval_paraphrase", _DIR / "paraphrase_items.py")
    paraphrase = importlib.util.module_from_spec(_SPEC)
    _SPEC.loader.exec_module(paraphrase)
finally:
    sys.path.remove(str(_DIR))


def test_every_clause_covered_passes():
    assert paraphrase.check_covered(3, [((1, 2), "가"), ((3,), "나")]) == []
    for clauses, requirements in zip(paraphrase.REQUESTS, paraphrase.REQUIREMENTS, strict=True):
        assert paraphrase.check_covered(len(clauses), requirements) == []


def test_missing_or_unknown_clause_is_caught():
    assert paraphrase.check_covered(3, [((1,), "가"), ((3,), "나")]) == ["조항 2: 덮는 요구사항이 없음"]
    assert paraphrase.check_covered(1, [((1, 4), "가")]) == ["조항 4: 원문에 없음"]
