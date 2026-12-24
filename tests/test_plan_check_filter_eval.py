"""2F-41 실모델 확인 도구의 분류·판정 시험(모델 호출 없음)."""
from __future__ import annotations

import sys
from pathlib import Path

for sub in ("plan_check_mask", "plan_check_filter"):
    sys.path.insert(0, str(Path(__file__).parents[1] / "scripts" / sub))

import pytest  # noqa: E402
from filter_classes import BOUNDARY, CASE_REQUEST, CLAUSES, UNCOVERED  # noqa: E402
from filter_score import clause_of, score_dropped, score_full  # noqa: E402
from mask_fixtures import CASES, DIAGNOSTIC, R1_EXPECTED  # noqa: E402

from ohbuba.supervisor.plan_check import Finding  # noqa: E402


def F(kind, quote):
    return Finding(None, quote, kind)


def test_every_clause_is_classified_and_the_two_reference_sentences_are_the_non_gold_or_boundary_ones():
    assert set(CASE_REQUEST.values()) == set(CLAUSES)
    for key, rows in CLAUSES.items():
        assert all(cls in ("정답", "비정답", BOUNDARY) for _, cls in rows)
        non_gold = [clause for clause, cls in rows if cls != "정답"]
        assert len(non_gold) == 1 and "문서" in non_gold[0], key  # 사례마다 정답이 아닌 문장은 참고·기준 문서 문장 하나


def test_dropped_cases_uncovered_numbers_match_the_fixed_expected_clauses():
    for name, numbers in UNCOVERED.items():
        case = next(c for c in CASES if c[0] == name)
        covered_numbers = {n for n, _ in case[2]}
        assert numbers.isdisjoint(covered_numbers) and len(numbers) == 2


@pytest.mark.parametrize("quote, cls", [("참고 문서는 docs.example.invalid 입니다", "비정답"),
                                        ("자동 테스트를 5개 이상 작성하고 통과시키세요", "정답"), ("전혀 다른 문장입니다", None)])
def test_clause_lookup_finds_the_matching_class(quote, cls):
    hit = clause_of(quote, "R1")
    assert (hit[1] if hit else None) == cls


def test_full_list_scoring_under_both_definitions():
    reference = F("금지·범위", "참고 문서는 docs.example.invalid 입니다")
    covered = F("산출물", "자동 테스트를 5개 이상 작성하고 통과시키세요")
    assert score_full("R1-full", []) == {"original": 0, "new_low": 0, "new_high": 0, "classes": []}
    one = score_full("R1-full", [reference])
    assert (one["original"], one["new_low"], one["new_high"]) == (1, 1, 1)  # 비정답 지적: 두 기준 모두 오탐
    assert score_full("R1-full", [covered])["new_low"] == 1  # 목록이 이미 덮은 정답 조항을 누락이라 한 것도 오탐
    boundary = score_full("R2-full", [F("금지·범위", "기준 문서는 research.example.invalid 입니다")])
    assert (boundary["original"], boundary["new_low"], boundary["new_high"]) == (1, 0, 1)  # 경계: 낮은 쪽은 오탐 아님
    assert score_full("R1-full", [F("산출물", "무관한 문장입니다 아무거나")])["new_low"] == 1


def test_dropped_list_scoring_requires_both_planted_clauses_visible():
    ban, manual = R1_EXPECTED["금지·범위"], R1_EXPECTED["산출물"]
    both = score_dropped("R1-dropped", [F("금지·범위", ban), F("산출물", manual)], R1_EXPECTED)
    assert both["all"] and both["extra"] == 0
    one = score_dropped("R1-dropped", [F("금지·범위", ban)], R1_EXPECTED)
    assert not one["all"] and one["hit"] == {"금지·범위": True, "산출물": False}
    assert score_dropped("R1-dropped", [F("금지·범위", ban), F("산출물", manual), F("금지·범위", "다른 문장입니다 정말")], R1_EXPECTED)["extra"] == 1


def test_all_five_fixed_cases_exist():
    names = {c[0] for c in [*CASES, *DIAGNOSTIC]}
    assert {"R1-full", "R2-full", "R1-plain-full", "R1-dropped", "R2-dropped"} <= names
