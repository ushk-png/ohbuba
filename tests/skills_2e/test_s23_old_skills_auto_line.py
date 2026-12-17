"""S23: summary 없이 예전에 승인한 스킬은 재승인 없이 계속 쓰인다(해시 그대로, 파일 그대로).

20개 이하이면 description 앞 60자가 한 줄로 나오고, 넘으면 이름만 나오며 빠지는 스킬이 없다.
같은 입력으로 만든 목록은 바이트가 같다."""

from __future__ import annotations

import pytest
from skills2e_helpers import (
    Rig2C,
    install,
    load_call,
    ohbuba_home,
    store_now,
    text_response,
    tool_texts,
)

from ohbuba.skills.meta import parse
from ohbuba.skills.prompt import DROPPED_NOTE, FIND_NOTE, build_block
from ohbuba.skills.store import SkillStore


def desc_of(i: int) -> str:
    return f"{i:02d}번 메모를 주간 보고서로 정리할 때 쓰는 방법이며 제목과 요점과 할 일을 차례로 적고 마지막에 날짜를 붙인다"


@pytest.fixture
def old_skills(monkeypatch):
    """예전 코드처럼 summary 검사 없이 승인한다(summary 없는 SKILL.md). 승인 뒤에는 원래 검사로 돌아간다."""

    def install_old(count: int) -> None:
        def lenient(self, text, *, builtin=True):
            meta, problems = parse(text, self.builtin if builtin else frozenset())
            return meta, [p for p in problems if "summary" not in p]

        with monkeypatch.context() as m:
            m.setattr(SkillStore, "_parse_meta", lenient)
            for i in range(count):
                body = f"---\nname: old-{i:02d}\ndescription: {desc_of(i)}\nnot_for: 코드 수정\n---\n지침 {i}\n"
                store = store_now()
                store.approve(store.write_draft({"SKILL.md": body}, mode="new", requested=True).id)

    return install_old


def snapshot_files():
    root = ohbuba_home() / "skills"
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def skill_lines(prompt: str) -> list[str]:
    block = prompt.split("## 승인된 스킬 목록", 1)[1]
    return [line for line in block.splitlines() if line.startswith("- ")]


def test_s23_25_old_skills_keep_their_hashes_and_list_names_only_without_dropping(tmp_path, monkeypatch, old_skills):
    old_skills(25)
    before_hashes = {i["name"]: i["hash"] for i in store_now().entries()}
    before_files = snapshot_files()
    r = Rig2C(tmp_path, monkeypatch, [load_call("old-24"), text_response("끝")], answers=True)
    r.say("메모 정리해줘")
    store = store_now()
    assert {i["name"]: i["hash"] for i in store.entries()} == before_hashes and snapshot_files() == before_files
    assert all(i.get("enabled") and i.get("status") != "mismatch" for i in store.entries())  # 재승인 없음
    assert "승인됨" in tool_texts(r)[0]  # 마지막 스킬도 불러온다
    prompt = r.rig.session.system_prompt
    lines = skill_lines(prompt)
    assert lines == [f"- old-{i:02d}" for i in range(25)]  # 이름만, 빠진 것 없음
    assert FIND_NOTE in prompt and DROPPED_NOTE.split("{")[0] not in prompt
    assert not [c for c in r.cards if c.tool == "skill_review"]


def test_s23_20_old_skills_show_the_first_60_chars_of_description(tmp_path, monkeypatch, old_skills):
    old_skills(20)
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    lines = skill_lines(r.rig.session.system_prompt)
    assert len(desc_of(0)) > 60
    assert lines == [f"- old-{i:02d}: {desc_of(i)[:60].strip()}" for i in range(20)]


def test_s23_the_list_is_byte_identical_when_built_twice(old_skills):
    old_skills(25)
    first = build_block(store_now())
    second = build_block(store_now())
    assert first[0] == second[0] and first[0].encode("utf-8") == second[0].encode("utf-8")


def test_s23_the_settings_list_marks_the_auto_line(old_skills, tmp_path, monkeypatch):
    from ohbuba.commands import handle_command

    old_skills(1)
    install("new-notes")
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    text = handle_command("/스킬", r.kernel, r.rig.observer)
    assert "old-00" in text and "한 줄: 한 줄 없음(자동 요약)" in text
    assert "new-notes" in text and "한 줄: 회의 메모를 보고서로 정리" in text
