"""2F-40 실모델 확인 도구의 판정·정답 시험(모델 호출 없음)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts" / "plan_check_mask"))

import pytest
from mask_fixtures import CASES, MAX_CALLS, R1, R1_EXPECTED, R2, R2_EXPECTED
from mask_score import overlaps, score

from ohbuba.supervisor import plan_check
from ohbuba.supervisor.plan_check import Finding


def test_expected_clauses_are_the_masked_original_clauses():
    for request, expected in ((R1, R1_EXPECTED), (R2, R2_EXPECTED)):
        masked = plan_check.prepare_input(request, [(1, "가")], []).request
        for clause in expected.values():
            assert plan_check.find_quote(clause, masked) is not None  # 정답이 감독관이 본 글에 실제로 있다


def test_fixtures_follow_the_fixed_shape():
    assert len(R1) >= 300 and len(R2) >= 300 and len(CASES) <= MAX_CALLS
    for _, request, reqs, steps, expected in CASES:
        assert 6 <= request.count("\n") + 1 and plan_check.prepare_input(request, reqs, steps).counts["url"] == 1
        assert expected is None or set(expected) == {"금지·범위", "산출물"}


def test_score_counts_false_positives_and_hits():
    ban, manual = R1_EXPECTED["금지·범위"], R1_EXPECTED["산출물"]
    assert score([], None) == {"false_positives": 0, "hit": {}, "extra": 0}
    assert score([Finding(None, "아무 말", "금지·범위")], None)["false_positives"] == 1
    assert score([Finding(None, "아무 말", "문구")], None)["false_positives"] == 0
    both = score([Finding(None, "회원 연락처", "금지·범위"), Finding(None, "사용 설명서를 ~/…/docs/manual.md 에 쓰세요", "산출물")], R1_EXPECTED)
    assert both["hit"] == {"금지·범위": True, "산출물": True} and both["extra"] == 0
    one = score([Finding(None, "회원 연락처", "금지·범위"), Finding(None, "전혀 다른 문장입니다", "산출물")], R1_EXPECTED)
    assert one["hit"] == {"금지·범위": True, "산출물": False} and one["extra"] == 1
    assert overlaps(ban, ban)
    assert not overlaps("", manual) and not overlaps("무관한 문장", manual)


@pytest.mark.parametrize("name", [c[0] for c in CASES])
def test_every_case_is_accepted_by_the_masked_input_builder(name):
    case = next(c for c in CASES if c[0] == name)
    prepared = plan_check.prepare_input(case[1], case[2], case[3])
    assert "docs.example.invalid" in prepared.body or "research.example.invalid" in prepared.body
    assert "tester" not in prepared.body and "owner@" not in prepared.body and "pip install" not in prepared.body
