"""스킬의 필수 단계(must): 답에 단계별 보고가 없으면 한 번 되돌리고, 있으면 호출이 늘지 않는다."""
from __future__ import annotations

import pytest

from fakes import make_rig
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.skills import steps
from ohbuba.skills.meta import parse
from ohbuba.skills.store import SkillStore

FULL = "답\n[ideas #1] 했음: 20개\n[ideas #2] 뺌: 간단한 요청이라"
LOAD = tool_response(("skill_load", {"name": "ideas"}))


def md(must="must:\n  - 후보 20개 만들기\n  - 네 축 점수 매기기\n"):
    return f"---\nname: ideas\ndescription: 아이디어 내기\nsummary: 아이디어\n{must}---\n지침 본문\n"


def make(tmp_path, answers, text=None):
    text = md() if text is None else text
    store = SkillStore(ohbuba_home())
    store.approve(store.write_draft({"SKILL.md": text}, mode="new", requested=True).id)
    return make_rig(tmp_path, answers)


def final(rig):
    return rig.sink.responses[-1]


def test_reported_answer_costs_no_extra_call(tmp_path):
    rig = make(tmp_path, [LOAD, text_response(FULL)])
    rig.kernel.handle("해 줘")
    assert len(rig.model.requests) == 2 and "[ideas #1] 후보 20개 만들기" in str(rig.model.requests[1].messages)
    assert FULL in final(rig).text


def test_missing_report_is_sent_back_once(tmp_path):
    rig = make(tmp_path, [LOAD, text_response("줄여서 답"), text_response(FULL)])
    rig.kernel.handle("해 줘")
    assert len(rig.model.requests) == 3 and "[ideas #2]" in rig.model.requests[2].messages[-1]["content"] + str(rig.model.requests[2].messages[-2:])
    assert FULL in final(rig).text and "줄여서 답" not in final(rig).text


def test_still_missing_is_delivered_with_a_warning(tmp_path):
    rig = make(tmp_path, [LOAD, text_response("줄여서 답"), text_response("또 줄인 답")])
    rig.kernel.handle("해 줘")
    assert len(rig.model.requests) == 3 and "또 줄인 답" in final(rig).text
    assert "필수 단계 보고가 빠졌습니다: [ideas #1], [ideas #2]" in final(rig).status


def test_mentioned_skill_is_checked_too(tmp_path):
    rig = make(tmp_path, [text_response("답"), text_response(FULL)])
    rig.kernel.handle("ideas로 해 줘")
    assert len(rig.model.requests) == 2


def test_question_back_waits_for_the_next_turn(tmp_path):
    rig = make(tmp_path, [LOAD, text_response("누구용인가요?"), text_response("답"), text_response(FULL),
                          text_response("다른 답")])
    rig.kernel.handle("해 줘")
    assert len(rig.model.requests) == 2
    rig.kernel.handle("개인용")
    assert len(rig.model.requests) == 4
    rig.kernel.handle("고마워")  # 확인을 마친 뒤의 말에는 붙지 않는다
    assert len(rig.model.requests) == 5


def test_skill_without_must_is_unchanged(tmp_path):
    rig = make(tmp_path, [LOAD, text_response("답")], text=md(must=""))
    rig.kernel.handle("해 줘")
    assert len(rig.model.requests) == 2 and "필수 단계" not in str(rig.model.requests[1].messages)


@pytest.mark.parametrize("answer,left", [
    ("[a #1] 했음: x", 0), ("- **[a #1]** 뺌 — 이유 있음", 0), ("[a #1]: 뺌: 이유", 0),
    ("[a #1] 뺌", 1), ("[a #1] 뺌:", 1), ("[a #1] 할 예정", 1), ("[a #11] 했음", 1), ("", 1),
])
def test_report_lines(answer, left):
    assert len(steps.missing(answer, {"a": ("단계",)})) == left


@pytest.mark.parametrize("must", ["must: 한 줄\n", "must:\n  - ''\n", "must:\n" + "  - x\n" * 13,
                                  f"must:\n  - {'가' * 101}\n"])
def test_bad_must_is_rejected(must):
    _, problems = parse(md(must=must))
    assert any("must" in p for p in problems)
