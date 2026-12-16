"""S13: "스킬로 저장할까요?" 제안은 한 작업에 한 번(설정이 꺼져 있으면 없음). 모델은 스킬을 직접 켜거나 만들기를 시작하지 못한다."""

from __future__ import annotations

import pytest
from skills2e_helpers import (
    Rig2C,
    call,
    draft_call,
    install,
    review_cards,
    skill_md,
    store_now,
    text_response,
    write_config,
)

from ohbuba.commands import handle_command
from ohbuba.errors import ToolError
from ohbuba.skills.review import NOT_REQUESTED, PROPOSAL

TWICE = f"정리했습니다.\n{PROPOSAL}\n다시 한 번: {PROPOSAL}"


def final_text(r):
    return r.rig.sink.responses[-1].text


def test_s13_the_proposal_appears_once_per_task(tmp_path, monkeypatch):
    r = Rig2C(tmp_path, monkeypatch, [text_response(TWICE)], answers=True)
    r.say("회의 메모 정리해줘")
    assert final_text(r).count(PROPOSAL) == 1


def test_s13_no_proposal_when_the_setting_is_off(tmp_path, monkeypatch):
    cfg = write_config({"skills": {"propose_after_task": False}})
    r = Rig2C(tmp_path, monkeypatch, [text_response(TWICE)], answers=True, config=cfg)
    r.say("회의 메모 정리해줘")
    assert PROPOSAL not in final_text(r) and "정리했습니다" in final_text(r)


def test_s13_yes_to_the_proposal_counts_as_a_request(tmp_path, monkeypatch):
    r = Rig2C(tmp_path, monkeypatch, [text_response(f"정리했습니다.\n{PROPOSAL}"), draft_call(skill_md("meeting-notes")),
                                      text_response("만들었습니다")], answers=True)
    r.say("회의 메모 정리해줘")
    r.say("네")
    card = review_cards(r)[0]
    assert card.skill_review["requested"] is True and card.warning is None


def test_s13_a_draft_the_model_starts_on_its_own_carries_a_strong_warning(tmp_path, monkeypatch):
    r = Rig2C(tmp_path, monkeypatch, [draft_call(skill_md("meeting-notes")), text_response("끝")], answers=False)
    r.approver.last_choice, r.approver.last_reason, r.approver.last_outcome = "alt", "", "answered"
    r.say("회의 메모 정리해줘")  # 만들기 요청이 없다
    card = review_cards(r)[0]
    assert card.skill_review["requested"] is False and card.warning == NOT_REQUESTED
    assert NOT_REQUESTED in card.reasons[0]
    assert r.kernel.skills_store().entry("meeting-notes") is None


def test_s13_yes_without_a_proposal_is_not_a_request(tmp_path, monkeypatch):
    r = Rig2C(tmp_path, monkeypatch, [text_response("정리했습니다."), draft_call(skill_md("meeting-notes")),
                                      text_response("끝")], answers=False)
    r.approver.last_choice, r.approver.last_reason, r.approver.last_outcome = "alt", "", "answered"
    r.say("회의 메모 정리해줘")
    r.say("네")
    assert review_cards(r)[0].skill_review["requested"] is False


def test_s13_the_model_cannot_turn_a_skill_on_but_can_turn_it_off(tmp_path, monkeypatch):
    install("meeting-notes")
    store_now().set_enabled("meeting-notes", False)
    steps = [call("ohbuba_command", {"command": "스킬 켜기", "args": {"name": "meeting-notes"}, "user_quote": "켜줘"}),
             text_response("끝")]
    r = Rig2C(tmp_path, monkeypatch, steps, answers=True)
    r.say("meeting-notes 스킬 켜줘")
    assert r.kernel.skills_store().entry("meeting-notes")["enabled"] is False
    out = handle_command("/스킬 켜기 meeting-notes", r.kernel, r.rig.observer, by_model=True)
    assert "직접" in out and r.kernel.skills_store().entry("meeting-notes")["enabled"] is False
    for words in ("/스킬 만들기 아무거나", "/스킬 검토", "/스킬 삭제 meeting-notes 확인", "/스킬 되돌리기 meeting-notes"):
        assert "직접" in handle_command(words, r.kernel, r.rig.observer, by_model=True)
    store_now().set_enabled("meeting-notes", True)
    handle_command("/스킬 끄기 meeting-notes", r.kernel, r.rig.observer, by_model=True)
    assert r.kernel.skills_store().entry("meeting-notes")["enabled"] is False


def test_s13_the_model_cannot_enable_through_the_store_either():
    install("meeting-notes")
    store = store_now()
    store.set_enabled("meeting-notes", False)
    with pytest.raises(ToolError) as info:
        store.set_enabled("meeting-notes", True, by="model")
    assert "사용자" in info.value.why
    assert store.entry("meeting-notes")["enabled"] is False
