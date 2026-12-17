"""F2(2F-6a): 스킬 초안 작성 안내에 이웃 스킬 구분 한 줄. 안내문 문구만 더하고 기존 승인된 스킬은 바뀌지 않는다."""

from __future__ import annotations

from skills2e_helpers import install, store_now

from ohbuba.tools.base import load_description

NEIGHBOR = "비슷해서 헷갈리는 이웃 스킬이 있으면 그 이름을 `not_for`에 적고, 어떤 경우에 그쪽으로 가야 하는지 한 줄로 쓴다"


def test_f2_draft_guide_has_the_neighbor_line():
    assert NEIGHBOR in load_description("skill_draft_write")


def test_f2_existing_approved_skills_are_unchanged():
    install("report-notes")
    before = store_now().entry("report-notes")["hash"]
    load_description("skill_draft_write")
    store = store_now()
    assert store.entry("report-notes")["hash"] == before and store.verify("report-notes")
