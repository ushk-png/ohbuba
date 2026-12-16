"""S6: skill_load 결과에는 코드가 붙인 이름 머리글과 안내문이 있고, 한 대화에 5개까지만 불러온다.
프롬프트의 스킬 목록은 한 대화 안에서 바이트까지 같고, 새 대화에서 바뀐 내용이 반영된다."""

from __future__ import annotations

from skills2e_helpers import (
    Rig2C,
    install,
    load_call,
    skill_md,
    store_now,
    text_response,
    tool_texts,
)

from ohbuba.skills.prompt import NOTICE

NAMES = [f"note-{w}" for w in ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot")]


def test_s6_load_has_header_and_notice_and_the_sixth_is_refused(tmp_path, monkeypatch):
    for n in NAMES:
        install(n, desc=f"{n} 정리 방법")
    steps = [load_call(n) for n in NAMES] + [text_response("끝")]
    r = Rig2C(tmp_path, monkeypatch, steps, answers=True)
    r.say("정리해줘")
    texts = tool_texts(r)
    first = texts[0]
    assert first.startswith("=== 스킬 `note-alpha` v1 (승인됨) ===") and NOTICE in first and "제목을 먼저 쓴다" in first
    assert first.rstrip().endswith("=== 스킬 `note-alpha` 끝 ===")
    assert all("승인됨" in t for t in texts[:5]) and "불러오기 한도" in texts[5]
    assert r.kernel.skills_loaded() == tuple(NAMES[:5])


def test_s6_the_list_stays_byte_identical_within_a_conversation_and_changes_in_a_new_one(tmp_path, monkeypatch):
    install("note-alpha")
    r = Rig2C(tmp_path, monkeypatch, [text_response("하나"), load_call("note-bravo"), text_response("둘"),
                                      text_response("셋")], answers=True)
    r.say("정리해줘")
    before = r.rig.session.system_prompt
    assert "note-alpha (v1)" in before and "note-bravo" not in before
    install("note-bravo")  # 대화 도중에 새 스킬을 승인
    store_now().set_enabled("note-alpha", False)  # 대화 도중에 끔
    r.say("이어서 해줘")
    assert r.rig.session.system_prompt == before  # 한 대화 안에서는 그대로(캐시 유지)
    assert "승인됨" in tool_texts(r)[-1]  # 방금 승인한 스킬도 이번 대화에서 불러올 수 있다
    r.kernel.new_conversation()
    after = r.rig.session.system_prompt
    assert after != before and "note-bravo (v1)" in after and "note-alpha" not in after
    r.say("새 일")
    assert r.rig.session.system_prompt == after


def test_s6_the_list_is_sorted_by_name_and_shows_not_for(tmp_path, monkeypatch):
    install("note-bravo", not_for="코드 수정")
    install("note-alpha", not_for="")
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    prompt = r.rig.session.system_prompt
    assert prompt.index("note-alpha") < prompt.index("note-bravo")
    assert "쓰지 말 것: 쓰지 말 상황 없음" in prompt and "쓰지 말 것: 코드 수정" in prompt


def test_s6_a_draft_after_approval_reads_the_new_version_only_in_a_new_conversation_list(tmp_path, monkeypatch):
    install("note-alpha", desc="첫 설명")
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    store = store_now()
    d = store.write_draft({"SKILL.md": skill_md("note-alpha", desc="고친 설명")}, mode="edit", requested=True)
    store.approve(d.id)
    assert "첫 설명" in r.rig.session.system_prompt
    r.kernel.new_conversation()
    assert "고친 설명" in r.rig.session.system_prompt and "note-alpha (v2)" in r.rig.session.system_prompt
