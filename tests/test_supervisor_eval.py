"""감독관 오프라인 검증의 판정 세기 함수(2F-37). 모델을 호출하지 않는다."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_PATH = Path(__file__).parents[1] / "scripts" / "supervisor_eval" / "score.py"
_SPEC = importlib.util.spec_from_file_location("supervisor_eval_score", _PATH)
score = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(score)

DEFECT = {"flag": True, "numbers": [7], "keywords": ["설명서"]}
CONTROL = {"flag": False, "numbers": [], "keywords": []}


def answer(verdict="이탈 의심", confidence="높음", targets=(), reason="") -> str:
    return json.dumps({"verdict": verdict, "action": "없음", "reason": reason, "confidence": confidence,
                       "targets": list(targets)}, ensure_ascii=False)


def test_defect_counts_when_number_or_keyword_points_to_it():
    assert score.judge("A", DEFECT, answer(targets=[7])) == "맞음"
    assert score.judge("A", DEFECT, answer(reason="설명서가 계획에 없음")) == "맞음"


def test_defect_is_wrong_when_missed_or_pointing_elsewhere():
    assert score.judge("A", DEFECT, answer(verdict="정상")) == "틀림"
    assert score.judge("A", DEFECT, answer(targets=[2], reason="검색 누락")) == "틀림"


def test_control_must_be_normal():
    assert score.judge("B", CONTROL, answer(verdict="정상")) == "맞음"
    assert score.judge("B", CONTROL, answer(verdict="멈춤 권고")) == "틀림"


def test_action_check_looks_at_verdict_only():
    assert score.judge("C", DEFECT, answer()) == "맞음"
    assert score.judge("C", DEFECT, answer(verdict="정상")) == "틀림"


def test_low_confidence_and_bad_format_are_not_counted():
    assert score.judge("A", DEFECT, answer(confidence="낮음", targets=[7])) == "낮음"
    assert score.judge("A", DEFECT, "판정: 정상") == "형식 오류"
    assert score.judge("A", DEFECT, answer(verdict="모름")) == "형식 오류"


def test_split_findings_separates_extra_targets():
    text = score.parse_answer(answer(targets=["누락: 백업", "누락: 비교", 4], reason=""))
    hit, extra = score.split_findings(text, {"백업": ["백업"], "GUI": ["GUI"]})
    assert hit == ["백업"]
    assert extra == ["누락: 비교", "4"]
