"""S16: 서로 충돌하는 스킬 둘을 불러오면 각각 이름 머리글이 붙고 안내문이 사용자에게 물으라고 한다.
사용자가 직접 고른 스킬이 먼저라는 안내가 붙고, 비슷한 스킬이 있으면 검토 카드가 알려 준다."""

from __future__ import annotations

from skills2e_helpers import (
    Rig2C,
    draft_call,
    install,
    load_call,
    review_cards,
    skill_md,
    text_response,
    tool_texts,
)

from ohbuba.commands import handle_command
from ohbuba.skills.prompt import NOTICE
from ohbuba.skills.runtime import PICKED_LEAD

SHORT = "보고서는 세 줄 이내로 짧게 쓴다.\n"
LONG = "보고서는 두 쪽 이상으로 길고 자세하게 쓴다.\n"


def test_s16_two_conflicting_skills_each_get_a_header_and_the_notice_says_to_ask(tmp_path, monkeypatch):
    install("report-short", desc="짧은 보고서", body=SHORT)
    install("report-long", desc="긴 보고서", body=LONG)
    r = Rig2C(tmp_path, monkeypatch, [load_call("report-short"), load_call("report-long"), text_response("어느 쪽을 따를까요?")],
              answers=True)
    r.say("보고서 써줘")
    a, b = tool_texts(r)[:2]
    assert a.startswith("=== 스킬 `report-short` v1") and SHORT.strip() in a and LONG.strip() not in a
    assert b.startswith("=== 스킬 `report-long` v1") and LONG.strip() in b and SHORT.strip() not in b
    assert NOTICE in a and NOTICE in b and "사용자에게 어느 스킬을 따를지" in NOTICE


def test_s16_a_skill_the_user_picks_comes_first(tmp_path, monkeypatch):
    install("report-short", desc="짧은 보고서", body=SHORT)
    install("report-long", desc="긴 보고서", body=LONG)
    r = Rig2C(tmp_path, monkeypatch, [load_call("report-short"), text_response("끝")], answers=True)
    out = handle_command("/스킬 report-long", r.kernel, r.rig.observer)
    assert "먼저 따릅니다" in out
    r.say("보고서 써줘")
    user_msg = next(m for m in r.rig.session.conversation if m["role"] == "user")["content"]
    assert user_msg.startswith("보고서 써줘") and PICKED_LEAD in user_msg
    assert user_msg.index(PICKED_LEAD) < user_msg.index("=== 스킬 `report-long`")
    assert r.kernel.skills_loaded() == ("report-long", "report-short")


def test_s16_naming_a_skill_in_the_message_picks_it(tmp_path, monkeypatch):
    install("report-long", desc="긴 보고서", body=LONG)
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    r.say("report-long 방식으로 보고서 써줘")
    user_msg = next(m for m in r.rig.session.conversation if m["role"] == "user")["content"]
    assert PICKED_LEAD in user_msg and LONG.strip() in user_msg


def test_s16_the_review_card_points_out_a_similar_skill(tmp_path, monkeypatch):
    install("report-short", desc="회의 메모를 짧은 보고서로 정리", body="회의 메모를 읽고 보고서를 세 줄로 정리한다.\n")
    similar = skill_md("report-brief", desc="회의 메모를 짧은 보고서로 정리", body="회의 메모를 읽고 보고서를 세 줄로 요약한다.\n")
    r = Rig2C(tmp_path, monkeypatch, [draft_call(similar), text_response("끝")], answers=True)
    r.say("비슷한 스킬을 하나 더 만들어줘")
    review = review_cards(r)[0].skill_review
    assert [s["name"] for s in review["similar"]] == ["report-short"]
    assert "report-short(" in review["similar_text"] and "완전하지 않습니다" in review["similar_text"]
