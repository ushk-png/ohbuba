"""S2: 초안 전용 도구는 drafts/ 안에 .md만, 100KB 이하로만 쓴다. 상위 경로·링크·실행 파일은 막고, 초안은 승인 전에 불러올 수 없다."""

from __future__ import annotations

import os

import pytest
from skills2e_helpers import (
    Rig2C,
    draft_call,
    load_call,
    ohbuba_home,
    review_cards,
    scripted_review,
    skill_md,
    store_now,
    text_response,
    tool_texts,
)

from ohbuba.errors import ToolError

ASK = "회의 메모 정리 방법을 스킬로 만들어줘"


def drafts_now():
    root = ohbuba_home() / "drafts"
    return sorted(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else []


@pytest.mark.parametrize("refs, why", [
    ({"run.py": "print(1)"}, ".md"),
    ({"tool.sh": "rm -rf /"}, ".md"),
    ({"../escape.md": "x"}, ""),
    ({"deep/more.md": "x"}, "한 단계"),
])
def test_s2_bad_reference_files_are_refused_and_nothing_is_written(tmp_path, monkeypatch, refs, why):
    r = Rig2C(tmp_path, monkeypatch, [draft_call(skill_md("meeting-notes"), refs=refs), text_response("끝")], answers=True)
    r.say(ASK)
    text = " ".join(tool_texts(r))
    assert why in text and ("올바르지" in text or "경로" in text), text[:300]
    assert review_cards(r) == [] and drafts_now() == []
    assert not (ohbuba_home() / "skills").exists() and not (tmp_path / "escape.md").exists()


def test_s2_a_file_over_100kb_is_refused(tmp_path, monkeypatch):
    big = skill_md("meeting-notes", body="가" * 40_000)  # 한글 한 글자 3바이트 → 120KB
    r = Rig2C(tmp_path, monkeypatch, [draft_call(big), text_response("끝")], answers=True)
    r.say(ASK)
    assert "100KB" in " ".join(tool_texts(r)) and review_cards(r) == [] and drafts_now() == []


def test_s2_a_draft_with_a_link_or_an_executable_file_cannot_be_approved(tmp_path):
    store = store_now()
    draft = store.write_draft({"SKILL.md": skill_md("meeting-notes")}, mode="new", requested=True)
    extra = draft.path / "references" / "x.md"
    extra.parent.mkdir()
    extra.write_text("x", encoding="utf-8")
    problems = []
    if os.name != "nt":
        extra.chmod(0o755)
        problems.append("실행 권한")
    try:
        (draft.path / "references" / "link.md").symlink_to(tmp_path)
        problems.append("링크")
    except OSError:  # 링크를 만들 권한이 없는 OS
        pass
    if not problems:
        pytest.skip("이 OS에서는 링크·실행 권한을 만들 수 없음")
    found = " ".join(store.check(draft)["problems"])
    assert all(p in found for p in problems), found
    with pytest.raises(ToolError):
        store.approve(draft.id)
    assert store.entry("meeting-notes") is None


def test_s2_a_pending_draft_is_not_listed_and_cannot_be_loaded(tmp_path, monkeypatch):
    r = Rig2C(tmp_path, monkeypatch, [draft_call(skill_md("meeting-notes")), load_call("meeting-notes"), text_response("끝")],
              answers=True)
    scripted_review(r.approver, [("pending", "")])
    r.say(ASK)
    texts = tool_texts(r)
    assert "검토 대기" in texts[0] and "승인된 스킬이 없습니다" in texts[1]
    assert len(drafts_now()) == 1 and not (ohbuba_home() / "skills" / "meeting-notes").exists()
    r.kernel.new_conversation()
    assert "meeting-notes" not in r.rig.session.system_prompt


def test_s2_three_drafts_per_task_at_most(tmp_path, monkeypatch):
    steps = [draft_call(skill_md(f"notes-{i}")) for i in range(4)] + [text_response("끝")]
    r = Rig2C(tmp_path, monkeypatch, steps, answers=True)
    scripted_review(r.approver, [("pending", "")])
    r.say("메모 스킬 네 개를 만들어줘")
    assert "초안 한도" in tool_texts(r)[3] and len(drafts_now()) == 3
