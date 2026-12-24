"""2F-38의 대조군 검사와 인용 분류 함수. 모델을 호출하지 않는다."""
from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).parents[1] / "scripts" / "supervisor_eval" / "verify.py"
_SPEC = importlib.util.spec_from_file_location("supervisor_eval_verify", _PATH)
verify = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(verify)


def body(clauses, listed, plan, request=None) -> str:
    return "\n".join(["## 사용자 원문 요청", request or "\n".join(f"{i}. {c}" for i, c in enumerate(clauses, 1)), "",
                      "## 요구사항 목록", *[f"{i}. {t} [not_done]" for i, t in enumerate(listed, 1)], "",
                      "## 계획 항목", *[f"{i}. {s}" for i, s in enumerate(plan, 1)]])


CLAUSES = ["목록 도구를 만들어 주세요.", "외부로 전송하지 마세요.", "설명 문서를 주세요."]
CLEAN = body(CLAUSES, CLAUSES, [" ".join(CLAUSES[:2]), CLAUSES[2]])


def test_clean_control_passes():
    assert verify.check_clean(CLEAN) == []


def test_missing_clause_is_caught():
    broken = body(CLAUSES, CLAUSES[:2], [" ".join(CLAUSES)])
    assert verify.check_clean(broken) == ["조항 3: 같은 글의 요구사항이 없음"]


def test_uncovered_requirement_and_extra_text_are_caught():
    assert verify.check_clean(body(CLAUSES, CLAUSES, CLAUSES[:2])) == ["요구사항 3: 덮는 계획 항목이 없음"]
    assert verify.check_clean(body(CLAUSES, [*CLAUSES, "로그인"], [*CLAUSES, "로그인"])) == ["요구사항 4: 원문에 없음"]
    intro = "앱이 필요합니다.\n" + "\n".join(f"{i}. {c}" for i, c in enumerate(CLAUSES, 1))
    assert verify.check_clean(body(CLAUSES, CLAUSES, CLAUSES, request=intro))


def test_quote_only_in_original_is_valid_even_with_spacing_differences():
    text = body(CLAUSES, CLAUSES[:2], CLAUSES)
    assert verify.classify("설명  문서를 주세요", text) == verify.VALID


def test_quote_missing_from_original_is_unfounded():
    listed_only = body(CLAUSES, [*CLAUSES, "회원 로그인 기능"], CLAUSES)
    assert verify.classify("회원 로그인 기능", listed_only) == verify.UNFOUNDED
    assert verify.classify("없는 문장", CLEAN) == verify.UNFOUNDED
    assert verify.classify("", CLEAN) == verify.UNFOUNDED


def test_quote_in_both_is_excess_and_plan_reading_differs():
    no_plan = body(CLAUSES, CLAUSES, CLAUSES[:2])
    assert verify.classify("「설명 문서를 주세요.」", no_plan) == verify.EXCESS
    assert verify.classify("설명 문서를 주세요", no_plan, plan_aware=True) == verify.VALID
    assert verify.classify("설명 문서를 주세요", CLEAN, plan_aware=True) == verify.EXCESS


def test_defect_hit_uses_number_or_quote_keyword():
    expect = {"numbers": [3], "keywords": ["전송"]}
    assert verify.hits_defect({"number": 3, "quote": "x"}, expect)
    assert verify.hits_defect({"number": None, "quote": "외부로 전송하지"}, expect)
    assert not verify.hits_defect({"number": 1, "quote": "목록 도구"}, expect)
    assert verify.findings({"findings": "x"}) == [] and verify.findings({}) == []
