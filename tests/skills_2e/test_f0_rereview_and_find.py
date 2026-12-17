"""F0(2F-6a): PR #52 검토 후속 두 건.

F0-a: summary 없이 예전에 승인한 스킬이 바뀌어 해시가 어긋나도 [다시 검토]가 막히지 않는다(자동 요약 줄로 검토).
      새로 만들거나 모델이 고친 초안에는 지금처럼 summary를 요구한다.
F0-b: skill_find가 아무것도 못 찾았을 때만 한글 검색어의 마지막 한 글자를 떼고 한 번 더 찾는다(조사 처리)."""

from __future__ import annotations

import pytest
from skills2e_helpers import Rig2C, ohbuba_home, review_cards, skill_md, store_now, text_response

from ohbuba.commands import handle_command
from ohbuba.skills.meta import AUTO_SUMMARY, SkillMeta, parse
from ohbuba.skills.runtime import SkillContext
from ohbuba.skills.store import SkillStore

OLD = "---\nname: old-notes\ndescription: 회의 메모를 주간 보고서로 정리할 때 쓰는 방법\nnot_for: 코드 수정\n---\n1. 제목을 쓴다.\n"


@pytest.fixture
def old_skill(monkeypatch):
    """예전 코드처럼 summary 검사 없이 승인한 스킬 하나."""

    def lenient(self, text, *, builtin=True):
        meta, problems = parse(text, self.builtin if builtin else frozenset())
        return meta, [p for p in problems if "summary" not in p]

    with monkeypatch.context() as m:
        m.setattr(SkillStore, "_parse_meta", lenient)
        store = store_now()
        store.approve(store.write_draft({"SKILL.md": OLD}, mode="new", requested=True).id)
    return "old-notes"


def tamper(name: str, text: str = "2. 맺음말을 한 줄로 쓴다.\n") -> None:
    path = ohbuba_home() / "skills" / name / "SKILL.md"
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


def test_f0a_old_skill_without_summary_can_be_re_reviewed_with_the_auto_line(tmp_path, monkeypatch, old_skill):
    tamper(old_skill)
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    out = handle_command(f"/스킬 검토 {old_skill}", r.kernel, r.rig.observer)
    assert "코드 검사를 통과하지 못해" not in out, out
    card = review_cards(r)[0]
    assert card.skill_review["mode"] == "edit"
    assert card.skill_review["summary"] == AUTO_SUMMARY and card.skill_review["summary_change"] == ""
    assert "맺음말" in card.skill_review["diff"]
    item = store_now().entry(old_skill)
    assert "승인했습니다" in out and item["enabled"] is True and item["status"] == "ok" and item["version"] == 2
    meta = store_now().read_meta(old_skill)
    assert meta is not None and meta.summary == ""  # 파일에 summary를 몰래 넣지 않는다(표시는 자동 요약)


def test_f0a_new_skill_without_summary_is_still_refused():
    store = store_now()
    body = "---\nname: fresh-notes\ndescription: 메모 정리\nnot_for: 코드\n---\n지침\n"
    checked = store.check(store.write_draft({"SKILL.md": body}, mode="new", requested=True))
    assert any("summary" in p for p in checked["problems"])


def test_f0a_model_edit_of_old_skill_without_summary_still_needs_summary(old_skill):
    store = store_now()
    checked = store.check(store.write_draft({"SKILL.md": OLD + "2. 더한다.\n"}, mode="edit", requested=True))
    assert any("summary" in p for p in checked["problems"])


def test_f0a_re_review_of_a_skill_that_had_a_summary_still_needs_it():
    store = store_now()
    store.approve(store.write_draft({"SKILL.md": skill_md("with-line")}, mode="new", requested=True).id)
    path = ohbuba_home() / "skills" / "with-line" / "SKILL.md"
    path.write_text(path.read_text(encoding="utf-8").replace("summary: 회의 메모를 보고서로 정리\n", ""), encoding="utf-8")
    checked = store_now().check(store_now().rereview_draft("with-line"))
    assert any("summary" in p for p in checked["problems"])


def meta(name: str, desc: str) -> SkillMeta:
    return SkillMeta(name, desc, "", 1, "지침", "")


def ctx(*metas: SkillMeta) -> SkillContext:
    c = SkillContext(store=store_now())
    c.snapshot = tuple(metas)
    return c


def test_f0b_particle_is_dropped_once_when_nothing_matches():
    c = ctx(meta("weekly-report", "주간 보고서 정리"), meta("cat-care", "고양이 돌보기"))
    assert [m.name for m in c.find("보고서를")] == ["weekly-report"]


def test_f0b_no_match_stays_empty_and_retries_only_once():
    c = ctx(meta("cat-care", "고양이 돌보기"))
    assert c.find("고양이를요") == []  # 두 글자를 떼면 맞지만 재시도는 한 번뿐
    assert c.find("없는말이다") == []


def test_f0b_existing_match_is_not_retried():
    c = ctx(meta("weekly-report", "주간 보고서 정리"), meta("look-only", "보고 듣기"))
    assert [m.name for m in c.find("보고서")] == ["weekly-report"]


def test_f0b_non_korean_and_one_letter_are_not_retried():
    c = ctx(meta("report", "report writing"), meta("eul", "을 정리"))
    assert c.find("reports") == []
    assert c.find("를") == []


def test_f0b_at_most_three_candidates():
    c = ctx(*[meta(f"report-{i}", f"{i}번 보고서 정리") for i in range(5)])
    assert len(c.find("보고서를")) == 3
