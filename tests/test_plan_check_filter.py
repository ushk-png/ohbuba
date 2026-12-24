"""계획 검토 표시 규칙과 공백이 든 경로(2F-41): 번호 없는 누락만 보이고 나머지는 숫자만 기록한다. 모델 호출 없음."""

from __future__ import annotations

import json
import re

import pytest

from ohbuba.supervisor import plan_check
from ohbuba.supervisor.plan_check import (
    Finding,
    hidden_counts,
    mask_text,
    parse_findings,
    pick_shown,
)
from test_plan_check import BAN, MANUAL, REQUEST, SCOPE, answer, events, join, notes, rig_for

ORIGINAL = REQUEST
NUMBERED = {"number": 4, "quote": "자동 테스트를 작성해 주세요", "kind": "산출물"}
WORDING = {"number": None, "quote": "동호회 회비 도구를 만들어", "kind": "문구"}
UNVERIFIED = {"number": None, "quote": "원문에 없는 결제 금지 조항", "kind": "금지·범위"}


def parsed(*rows):
    found, dropped = parse_findings(json.dumps({"findings": list(rows)}, ensure_ascii=False), ORIGINAL, [1, 2, 3, 4])
    return found, dropped


# 1~5 선택 규칙
def test_only_verified_numberless_ban_or_deliverable_findings_are_shown():
    found, dropped = parsed(BAN, MANUAL, NUMBERED, WORDING, UNVERIFIED, {**SCOPE, "number": 1})
    assert dropped == 1 and len(found) == 5
    assert [f.quote for f in pick_shown(found)] == [BAN["quote"], MANUAL["quote"]]  # 번호 있는 둘, 문구, 탈락은 보이지 않는다


def test_counts_do_not_overlap_and_cover_every_hidden_kind():
    numbered_wording = {**WORDING, "number": 2, "quote": "회원 연락처를 외부로"}
    found, dropped = parsed(BAN, NUMBERED, numbered_wording, WORDING, UNVERIFIED, {**MANUAL, "kind": "기타"})
    counts = hidden_counts(found)
    # 번호 있는 것(산출물 4, 문구 2) 2, 번호 없는 문구·기타 2, 표시만 남은 인용 0. 탈락 1은 따로 센다
    assert counts == {"hidden_numbered": 2, "hidden_wording": 2, "hidden": 0} and dropped == 1
    assert len(pick_shown(found)) == 1


def test_at_most_three_and_bans_come_before_deliverables():
    rows = [{"number": None, "quote": q, "kind": k} for q, k in (
        ("사용 설명서를 함께 주세요", "산출물"), ("자동 테스트를 작성해 주세요", "산출물"),
        ("회원 연락처를 외부로 전송하지 마세요", "금지·범위"), ("대상은 동호회 한 곳으로 한정합니다", "금지·범위"))]
    shown = pick_shown(parsed(*rows)[0])
    assert [f.kind for f in shown] == ["금지·범위", "금지·범위", "산출물"] and len(shown) == 3


@pytest.mark.parametrize("finding", [Finding(2, "가나다라마", "금지·범위"), Finding(None, "가나다라마", "문구"),
                                      Finding(None, "가나다라마", "기타"), Finding(1, "가나다라마", "산출물")])
def test_wrong_examples_are_not_visible(finding):
    assert not plan_check.visible(finding) and pick_shown([finding]) == []
    assert plan_check.visible(Finding(None, "가나다라마", "금지·범위")) and plan_check.visible(Finding(None, "가나다라마", "산출물"))


# 2 3 4 6 7 한 번 돌려서 본 전달과 기록
def run_with(tmp_path, *rows):
    rig, _, approver = rig_for(tmp_path, answer(*rows))
    rig.kernel.handle(REQUEST)
    join()
    return rig, approver


def test_numbered_finding_is_hidden_from_user_and_model_and_counted(tmp_path):
    rig, approver = run_with(tmp_path, BAN, NUMBERED)
    assert len(approver.lines) == 1 and "연락처" in approver.lines[0]
    assert not any("테스트" in text for text in approver.lines + notes(rig))
    done = dict(events(rig))["plan_check_done"]
    assert "shown=1," in done and "hidden_numbered=1," in done and "hidden_wording=0," in done and "dropped=0," in done


def test_numberless_wording_is_hidden_and_counted(tmp_path):
    rig, approver = run_with(tmp_path, WORDING)
    assert approver.lines == [] and notes(rig) == []
    done = dict(events(rig))["plan_check_done"]
    assert "shown=0," in done and "hidden_wording=1," in done and "hidden_numbered=0," in done


@pytest.mark.parametrize("row", [UNVERIFIED, {**UNVERIFIED, "number": 3}, {**UNVERIFIED, "kind": "문구"}])
def test_failed_quote_check_is_hidden_whatever_number_and_kind(tmp_path, row):
    rig, approver = run_with(tmp_path, row)
    assert approver.lines == [] and notes(rig) == []
    done = dict(events(rig))["plan_check_done"]
    assert "n=1,dropped=1,shown=0," in done and "hidden_numbered=0," in done and "hidden_wording=0," in done


def test_nothing_visible_means_no_notice_at_all(tmp_path):
    rig, approver = run_with(tmp_path, NUMBERED, {**SCOPE, "number": 1}, WORDING)
    assert approver.lines == [] and notes(rig) == []
    assert "plan_check_notice" not in [kind for kind, _ in events(rig)]


def test_records_hold_numbers_only_never_hidden_text(tmp_path):
    rig, _ = run_with(tmp_path, BAN, NUMBERED, WORDING, UNVERIFIED)
    for kind, detail in events(rig):
        for text in ("자동 테스트", "동호회 회비", "결제 금지", "연락처"):
            assert text not in detail, (kind, detail)
    done = dict(events(rig))["plan_check_done"]
    assert re.fullmatch(r"n=\d+,dropped=\d+,shown=\d+,in=\d+,out=\d+,sec=[\d.]+,usd=[\d.?]+,"
                        r"hidden_numbered=\d+,hidden_wording=\d+,hidden=\d+", done)


# 8 공백이 든 경로
@pytest.mark.parametrize("raw, expected", [
    ("C:\\Users\\Kim Minsu\\Docs\\a.txt 수정", "~/…/Docs/a.txt 수정"),
    ('"C:\\Users\\Kim Minsu\\My Docs\\a b.txt" 열기', "~/…/My Docs/a b.txt 열기"),
    ("/Users/Kim Minsu/Docs/a.txt 수정", "~/…/Docs/a.txt 수정"),
    ("'/Users/Kim Minsu/My Docs/a.txt' 열기", "~/…/My Docs/a.txt 열기"),
    ("/home/lee jun/work/x.py 보기", "~/…/work/x.py 보기"),
])
def test_account_names_with_spaces_are_removed_whole(raw, expected):
    masked, counts = mask_text(raw)
    assert masked == expected and counts["path"] == 1
    for name in ("Kim", "Minsu", "lee", "jun"):
        assert name not in masked


def test_a_plain_account_followed_by_prose_is_not_over_masked_and_masking_is_idempotent():
    assert mask_text("/Users/kim 폴더 정리 중 a/b")[0] == "~ 폴더 정리 중 a/b"
    text = "C:\\Users\\Kim Minsu\\Docs\\a.txt 와 /Users/Kim Minsu/x/y.py"
    once = mask_text(text)[0]
    assert mask_text(once)[0] == once
    assert plan_check.prepare_input(text, [(1, text)], [text]).body.count("Minsu") == 0
