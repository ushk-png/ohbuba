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
    assert "- note-alpha: " in before and "note-bravo" not in before
    install("note-bravo")  # 대화 도중에 새 스킬을 승인
    store_now().set_enabled("note-alpha", False)  # 대화 도중에 끔
    r.say("이어서 해줘")
    assert r.rig.session.system_prompt == before  # 한 대화 안에서는 그대로(캐시 유지)
    assert "승인됨" in tool_texts(r)[-1]  # 방금 승인한 스킬도 이번 대화에서 불러올 수 있다
    r.kernel.new_conversation()
    after = r.rig.session.system_prompt
    assert after != before and "- note-bravo: " in after and "note-alpha" not in after
    r.say("새 일")
    assert r.rig.session.system_prompt == after


def test_s6_the_list_is_sorted_by_name_and_shows_name_and_summary_only(tmp_path, monkeypatch):
    install("note-bravo", not_for="코드 수정")
    install("note-alpha", not_for="")
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    prompt = r.rig.session.system_prompt
    assert prompt.index("note-alpha") < prompt.index("note-bravo")
    # 설계서 Rev 1.2: 목록 한 줄은 이름과 summary만. 설명과 not_for는 넣지 않는다(skill_find 찾기 대상)
    assert "- note-alpha: 회의 메모를 보고서로 정리\n- note-bravo: 회의 메모를 보고서로 정리" in prompt
    assert "쓰지 말 것" not in prompt and "회의 메모를 보고서로 정리하는 방법" not in prompt


def test_s6_a_draft_after_approval_reads_the_new_version_only_in_a_new_conversation_list(tmp_path, monkeypatch):
    install("note-alpha", summary="첫 한 줄")
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    store = store_now()
    d = store.write_draft({"SKILL.md": skill_md("note-alpha", summary="고친 한 줄")}, mode="edit", requested=True)
    store.approve(d.id)
    assert "- note-alpha: 첫 한 줄" in r.rig.session.system_prompt
    r.kernel.new_conversation()
    assert "- note-alpha: 고친 한 줄" in r.rig.session.system_prompt and "첫 한 줄" not in r.rig.session.system_prompt


def test_s6_revised_three_skills_name_and_line_only_fixed_in_conversation(tmp_path, monkeypatch):
    """S6 수정(지시서 Rev 2.14.3): 3개 → `- 이름: 한 줄`(버전·not_for 없음), 대화 중 추가는 다음 새 대화부터."""
    for n, line in (("note-charlie", "셋째 한 줄"), ("note-alpha", "첫째 한 줄"), ("note-bravo", "둘째 한 줄")):
        install(n, summary=line, not_for="표식-쓰지말것")
    r = Rig2C(tmp_path, monkeypatch, [text_response("하나"), text_response("둘"), text_response("셋")], answers=True)
    r.say("정리해줘")
    before = r.rig.session.system_prompt
    block = before.split("## 승인된 스킬 목록", 1)[1]
    assert [ln for ln in block.splitlines() if ln.startswith("- ")] == [
        "- note-alpha: 첫째 한 줄", "- note-bravo: 둘째 한 줄", "- note-charlie: 셋째 한 줄"]
    assert "표식-쓰지말것" not in before and "(v1)" not in before
    install("note-delta", summary="넷째 한 줄")
    r.say("또")
    assert r.rig.session.system_prompt.encode("utf-8") == before.encode("utf-8")
    r.kernel.new_conversation()
    r.say("새 대화")
    assert "- note-delta: 넷째 한 줄" in r.rig.session.system_prompt
