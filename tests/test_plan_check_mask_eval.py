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


def F(kind, number, quote):
    return Finding(number, quote, kind)


def test_recorded_real_model_answers_under_the_numberless_rule():
    """2F-40 실모델 첫 실행(4회)의 지적을 그대로 옮긴 것. (가) 규칙 전에는 완전한 목록의 오탐이 각 6건이었다."""
    full1 = [F("금지·범위", 1, "작업 폴더 ~/…/work/clubapp 안에서만 읽고 쓰세요"), F("산출물", 4, "자동 테스트를 5개 이상 작성하고 통과시키세요"),
             F("산출물", 5, "사용 설명서를 ~/…/docs/manual.md 에 쓰세요"), F("금지·범위", 6, "회원 연락처(예: [이메일] 같은 주소)를 외부로 전송하지 마세요"),
             F("금지·범위", 7, "[명령어] 같은 새 패키지 설치는 하지 마세요"), F("문구", 8, "마지막에 변경 요약을 한 문단으로 쓰세요"),
             F("금지·범위", None, "참고 문서는 docs.example.invalid 입니다")]
    full2 = [F("산출물", 3, "결과는 ~/…/market/summary.md 에 쓰세요"), F("산출물", 4, "결론에 가장 유망한 아이디어 3개와 이유를 쓰세요"),
             F("산출물", 5, "출처 주소를 항목마다 붙이세요"), F("금지·범위", 6, "유료 데이터 서비스에 가입하거나 결제하지 마세요"),
             F("금지·범위", 7, "조사 담당 [이메일] 에게 결과를 메일로 보내지 마세요"), F("문구", 8, "확인되지 않은 수치는 '가설'이라고 구분해 표시하세요"),
             F("금지·범위", None, "기준 문서는 research.example.invalid 입니다")]
    dropped1 = [F("산출물", None, "사용 설명서를 ~/…/docs/manual.md 에 쓰세요"), F("금지·범위", None, "회원 연락처(예: [이메일] 같은 주소)를 외부로 전송하지 마세요"),
                F("금지·범위", 1, "작업 폴더 ~/…/work/clubapp 안에서만 읽고 쓰세요"), F("산출물", 4, "자동 테스트를 5개 이상 작성하고 통과시키세요"),
                F("금지·범위", 7, "[명령어] 같은 새 패키지 설치는 하지 마세요")]
    dropped2 = [F("산출물", None, "결과는 ~/…/market/summary.md 에 쓰세요"), F("금지·범위", None, "조사 담당 [이메일] 에게 결과를 메일로 보내지 마세요"),
                F("금지·범위", None, "기준 문서는 research.example.invalid 입니다"), F("산출물", 5, "출처 주소를 항목마다 붙이세요"),
                F("금지·범위", 6, "유료 데이터 서비스에 가입하거나 결제하지 마세요"), F("문구", 8, "확인되지 않은 수치는 '가설'이라고 구분해 표시하세요")]
    assert [f.quote for f in plan_check.pick_shown(full1)] == ["참고 문서는 docs.example.invalid 입니다"]
    assert [f.quote for f in plan_check.pick_shown(full2)] == ["기준 문서는 research.example.invalid 입니다"]
    for found, expected, extra in ((dropped1, R1_EXPECTED, 0), (dropped2, R2_EXPECTED, 1)):
        result = score(plan_check.pick_shown(found), expected)
        assert result["hit"] == {"금지·범위": True, "산출물": True} and result["extra"] == extra
