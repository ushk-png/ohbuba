"""스킬·도구를 자유롭게 쓰지 못하게 하던 경우들. 가장 큰 원인은 "이미 줬다"는 표시가 대화 내용과 따로 있던 것이다."""
from __future__ import annotations

import pytest

from fakes import make_rig
from ohbuba.config import ohbuba_home
from ohbuba.errors import ToolError
from ohbuba.kernel.compact import shrink_tool_results
from ohbuba.skills import guard
from ohbuba.skills.store import SkillStore
from ohbuba.tools.registry import default_registry
from ohbuba.tools.skill_tools import SkillFind, SkillLoad


def md(name="ideas", body="지침 본문", extra=""):
    return f"---\nname: {name}\ndescription: {name} 설명\nsummary: {name} 한 줄\n{extra}---\n{body}\n"


def approve(name="ideas", body="지침 본문", mode="new", refs=None):
    store = SkillStore(ohbuba_home())
    files = {"SKILL.md": md(name, body), **{f"references/{k}": v for k, v in (refs or {}).items()}}
    return store.approve(store.write_draft(files, mode=mode, requested=True).id)


def rig_with(tmp_path, *names, **kw):
    for name in names:
        approve(name, **kw)
    return make_rig(tmp_path, [])


def give(rig, text):
    rig.session.conversation.append({"role": "user", "content": text})


def ctx(rig):
    return rig.kernel._skills


def lose(rig):
    rig.session.conversation.clear()
    ctx(rig).note_lost()


def test_given_only_while_the_body_is_in_the_conversation(tmp_path):
    rig = rig_with(tmp_path, "ideas")
    give(rig, ctx(rig).load("ideas"))
    assert "이미 불러왔습니다" in ctx(rig).load("ideas")
    lose(rig)
    assert "지침 본문" in ctx(rig).load("ideas")


def test_lost_skills_do_not_fill_the_limit(tmp_path):  # 3
    names = [f"s{i}" for i in range(7)]
    rig = rig_with(tmp_path, *names)
    for name in names[:5]:
        give(rig, ctx(rig).load(name))
    with pytest.raises(ToolError, match="5개까지"):
        ctx(rig).load("s5")
    lose(rig)
    for name in names[1:6]:
        give(rig, ctx(rig).load(name))
    with pytest.raises(ToolError, match="5개까지"):  # 사라졌던 것을 다시 부르는 것도 자리가 필요하다
        ctx(rig).load("s0")


def test_edited_and_reapproved_skill_is_given_again(tmp_path):  # 6
    rig = rig_with(tmp_path, "ideas")
    give(rig, ctx(rig).load("ideas"))
    approve("ideas", "새 지침", mode="edit")
    text = ctx(rig).load("ideas")
    assert "새 지침" in text and "이전 버전 지침은 버리고" in text
    give(rig, text)
    assert "이미 불러왔습니다" in ctx(rig).load("ideas")


def test_large_references_are_loaded_one_at_a_time(tmp_path):  # 8
    rig = rig_with(tmp_path, "ideas", refs={"a.md": "가" * 5000, "b.md": "나" * 5000})
    body = ctx(rig).load("ideas")
    assert "references/a.md" in body and "가가가" not in body
    give(rig, body)
    part = ctx(rig).load_ref("ideas", "a.md")
    assert "가" * 5000 in part and "지침 본문" not in part
    with pytest.raises(ToolError, match="참고 파일이 없음"):
        ctx(rig).load_ref("ideas", "c.md")
    lose(rig)
    assert "지침 본문" in ctx(rig).load_ref("ideas", "references/b.md")


def test_small_references_stay_attached(tmp_path):
    rig = rig_with(tmp_path, "ideas", refs={"a.md": "작은 참고"})
    assert "작은 참고" in ctx(rig).load("ideas")


def test_shrunk_result_of_an_action_says_it_already_ran():  # 9
    calls = [{"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": "{}"}}
             for i, n in enumerate(["telegram_send", "files_read"] + ["files_read"] * 6)]
    conv = [{"role": "assistant", "content": "", "tool_calls": calls}]
    conv += [{"role": "tool", "tool_call_id": f"c{i}", "content": "보냄 " + "x" * 5000} for i in range(8)]
    shrink_tool_results(conv, frozenset({"telegram_send"}))
    assert "다시 실행하지 마세요" in conv[1]["content"] and "보냄" in conv[1]["content"]
    assert "다시 읽으세요" not in conv[1]["content"] and "다시 읽으세요" in conv[2]["content"]


@pytest.mark.parametrize("command,denied", [
    ("cat {h}/skills/ideas/SKILL.md", False),
    ("ls {h}/tools && head -5 {h}/drafts/x/SKILL.md", False),
    ("grep -r 지침 {h}/skills | wc -l", False),
    ("cat {h}/registry.json", True),
    ("ls {h}/skill_trash", True),
    ("cat {h}/skills/../registry.json", True),
    ("cat {h}/skills/x > {h}/skills/y", True),
    ("rm {h}/skills/ideas/SKILL.md", True),
    ("cat {h}/skills/x; rm -r {h}/skills", True),
    ("cat $(echo {h}/skills/x)", True),
    ("LESS=1 cat {h}/skills/x", True),
    ("rg --pre sh x {h}/skills", True),
])
def test_shell_may_only_read_skill_and_tool_folders(tmp_path, command, denied):  # 12
    home = str(ohbuba_home())
    assert guard.shell_denied(command.format(h=home), ohbuba_home=home, home=str(tmp_path)) is denied


def test_skill_approved_mid_conversation_is_announced_once(tmp_path):  # 13
    rig = make_rig(tmp_path, [])
    assert ctx(rig).new_since_start() == []
    approve("late")
    assert ctx(rig).new_since_start() == ["late"] and ctx(rig).new_since_start() == []
    ctx(rig).allowed = frozenset()
    approve("later")
    assert ctx(rig).new_since_start() == []


def test_announcement_reaches_the_model(tmp_path):  # 13
    from ohbuba.models.fake import text_response
    rig = make_rig(tmp_path, [text_response("답")])
    approve("late")
    rig.kernel.handle("해 줘")
    assert "승인하거나 켠 스킬: late" in str(rig.model.requests[0].messages)


def test_unknown_user_tool_says_new_conversation():  # 14
    with pytest.raises(ToolError) as caught:
        default_registry().prepare("user_new", "{}")
    assert "새 대화" in caught.value.next_step
    with pytest.raises(ToolError) as other:
        default_registry().prepare("nope", "{}")
    assert "새 대화" not in other.value.next_step


def test_search_miss_lists_every_skill(tmp_path):  # 15
    rig = rig_with(tmp_path, "slides", "notes")
    ctx(rig).find_on = True
    text = SkillFind().run({"keyword": "발표자료"}, rig.kernel._env).text
    assert "slides: slides 한 줄" in text and "notes" in text


def test_near_names_resolve_or_are_suggested(tmp_path):  # 19
    rig = rig_with(tmp_path, "weekly-report")
    result = SkillLoad().run({"name": "Weekly_Report"}, rig.kernel._env)
    assert result.meta["skill"] == "weekly-report" and "지침 본문" in result.text
    with pytest.raises(ToolError) as caught:
        ctx(rig).load("weekly-reprot")
    assert "비슷한 이름: weekly-report" in caught.value.next_step


def test_import_fills_long_or_missing_text_and_leaves_licence(tmp_path):  # 16
    folder = tmp_path / "pack"
    folder.mkdir()
    long = "긴 설명 " * 60
    (folder / "SKILL.md").write_text(f"---\nname: pack\ndescription: {long}\n---\n본문\n", encoding="utf-8")
    (folder / "LICENSE.txt").write_text("MIT", encoding="utf-8")
    (folder / "Thumbs.db").write_bytes(b"\0")
    store = SkillStore(ohbuba_home())
    draft = store.import_path(str(folder))
    checked = store.check(draft)
    assert checked["problems"] == [] and long.strip() in checked["files"]["SKILL.md"]
    assert len(draft.meta["adjusted"]) == 2 and "LICENSE.txt" not in checked["files"]
    (folder / "LICENSE.py").write_text("print()", encoding="utf-8")
    with pytest.raises(ToolError, match="넣을 수 없는 파일"):
        store.import_path(str(folder))


def test_files_the_os_adds_do_not_turn_a_skill_off(tmp_path):  # 17
    rig = rig_with(tmp_path, "ideas")
    store = ctx(rig).store
    (store.active_dir("ideas") / "Thumbs.db").write_bytes(b"\0\1")
    assert store.verify("ideas")
    (store.active_dir("ideas") / "extra.md").write_text("x", encoding="utf-8")
    assert not store.verify("ideas")


def searching(tmp_path, *texts):
    store = SkillStore(ohbuba_home())
    for text in texts:
        store.approve(store.write_draft({"SKILL.md": text}, mode="new", requested=True).id)
    return make_rig(tmp_path, [])


SLIDES = md("slides", extra="triggers:\n  - 발표자료\n  - ppt\n")
MINUTES = "---\nname: meeting-notes\ndescription: 회의 녹취를 회의록으로 적는다\nsummary: 회의록 작성\n---\n지침\n"


@pytest.mark.parametrize("message", ["내일 발표 자료 부탁해", "PPT 하나 만들어줘"])
def test_trigger_phrases_find_the_skill(tmp_path, message):
    rig = searching(tmp_path, SLIDES, MINUTES)
    assert [m.name for m in ctx(rig).find(message)][0] == "slides"
    assert ctx(rig).candidates(message).startswith("- slides:")


@pytest.mark.parametrize("message,found", [
    ("어제 회의 녹취 넘겨줄게", True),
    ("meeting 잡아줘", True),
    ("회의 몇 시야?", False),  # 설명 낱말 하나만으로는 붙이지 않는다
    ("meetings.py 고쳐줘", False),
    ("meeting-notes 스킬 쓰지 말고 회의 녹취 옮겨줘", False),
    ("안녕", False),
])
def test_candidates_from_the_users_words(tmp_path, message, found):
    rig = searching(tmp_path, MINUTES)
    assert bool(ctx(rig).candidates(message)) is found


def test_candidate_is_attached_once_per_conversation(tmp_path):
    from ohbuba.models.fake import text_response
    rig = searching(tmp_path, SLIDES)
    rig = make_rig(tmp_path, [text_response("답"), text_response("답")])
    rig.kernel.handle("ppt 해줘")
    assert "맞을 수 있는 스킬" in str(rig.model.requests[0].messages[-2:]) and "- slides:" in str(rig.model.requests[0].messages)
    rig.kernel.handle("ppt 또 해줘")
    assert str(rig.model.requests[1].messages).count("맞을 수 있는 스킬") == 1


def test_too_many_triggers_are_refused():
    from ohbuba.skills.meta import parse
    bad = md(extra="triggers:\n" + "  - 가\n" * 9)
    assert any("triggers" in p for p in parse(bad)[1])
