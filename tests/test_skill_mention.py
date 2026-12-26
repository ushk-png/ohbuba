"""메시지에 스킬 이름을 말하면 붙고, 쓰지 말라고 하면 붙지 않는다."""
from __future__ import annotations

import pytest

from fakes import make_rig
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response
from ohbuba.skills.mention import mentioned
from ohbuba.skills.store import SkillStore


@pytest.mark.parametrize("message", [
    "meeting-report 스킬로 해 줘", "meeting report로 정리해", "Meeting_Report 써줘", "meetingreport를 써서 해",
    "meeting-report를 사용해서, 다른 건 쓰지 말고", "use meeting-report, don't use anything else",
    "meeting-report 말고는 쓰지 마. 아니 meeting-report 써",
])
def test_name_is_found(message):
    assert mentioned("meeting-report", message)


@pytest.mark.parametrize("message", [
    "meeting-report 쓰지 말고 답해", "meeting report 스킬은 사용하지 마", "meeting-report 말고 그냥 해", "meeting-report 빼고 해",
    "meeting-report 없이 해 줘", "meeting-report 스킬 안 써도 돼", "don't use meeting-report here", "answer without the meeting report skill",
    "src/meeting-report/a.py 열어", "meeting-report.md 읽어", "meeting-reports 목록",
])
def test_name_is_not_used(message):
    assert not mentioned("meeting-report", message)


@pytest.mark.parametrize("message,loaded", [("meeting report로 정리해", ("meeting-report",)),
                                            ("meeting-report 쓰지 말고 답해", ())])
def test_kernel_attaches_by_mention(tmp_path, message, loaded):
    store = SkillStore(ohbuba_home())
    draft = store.write_draft({"SKILL.md": "---\nname: meeting-report\ndescription: 회의 정리\nsummary: 회의 정리\n---\n지침 본문\n"},
                              mode="new", requested=True)
    store.approve(draft.id)
    rig = make_rig(tmp_path, [text_response("끝")])
    rig.kernel.handle(message)
    assert rig.kernel.skills_loaded() == loaded
    assert ("지침 본문" in str(rig.model.requests[0].messages)) is bool(loaded)
