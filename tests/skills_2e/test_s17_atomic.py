"""S17: 승인 도중 디스크 쓰기가 실패하면 이전 상태가 그대로 남는다. 같은 이름의 새 스킬과 내장 도구 이름은 초안 단계에서 막힌다."""

from __future__ import annotations

import os

import pytest
from skills2e_helpers import (
    Rig2C,
    draft_call,
    install,
    ohbuba_home,
    review_cards,
    skill_md,
    store_now,
    text_response,
    tool_texts,
)

import ohbuba.skills.store as store_mod


def leftovers():
    root = ohbuba_home() / "skills"
    return [p.name for p in root.iterdir() if p.name.startswith(".")]


def fail_on(monkeypatch, what):
    real_replace = os.replace
    real_save = store_mod.SkillStore._save_registry

    def bad_replace(src, dst):
        if what == "swap" and str(src).rsplit(os.sep, 1)[-1].startswith(".") and ".new-" in str(src):
            raise OSError(28, "No space left on device")
        return real_replace(src, dst)

    def bad_save(self, data):
        if what == "registry":
            raise OSError(28, "No space left on device")
        return real_save(self, data)

    monkeypatch.setattr(store_mod.os, "replace", bad_replace)
    monkeypatch.setattr(store_mod.SkillStore, "_save_registry", bad_save)


@pytest.mark.parametrize("what", ["swap", "registry"])
def test_s17_a_disk_failure_during_approval_keeps_the_old_version(tmp_path, monkeypatch, what):
    install("meeting-notes", body="옛 지침\n")
    before = store_now().active_files("meeting-notes")
    r = Rig2C(tmp_path, monkeypatch, [draft_call(skill_md("meeting-notes", body="새 지침\n"), mode="edit"), text_response("끝")],
              answers=True)
    with pytest.MonkeyPatch.context() as mp:  # 승인하는 동안에만 디스크 실패를 흉내 낸다
        fail_on(mp, what)
        r.say("meeting-notes 스킬을 고쳐줘")
    assert len(review_cards(r)) == 1
    store = store_now()
    item = store.entry("meeting-notes")
    assert item["version"] == 1 and item["enabled"] and store.verify("meeting-notes")
    assert store.active_files("meeting-notes") == before and leftovers() == []
    assert "검토 대기" in tool_texts(r)[0]  # 초안은 남아 다시 승인할 수 있다
    assert len(store.drafts()) == 1


def test_s17_a_new_skill_cannot_take_an_existing_name(tmp_path, monkeypatch):
    install("meeting-notes")
    r = Rig2C(tmp_path, monkeypatch, [draft_call(skill_md("meeting-notes", body="다른 지침\n")), text_response("끝")],
              answers=True)
    r.say("회의 메모 스킬을 새로 만들어줘")
    assert "이미 있습니다" in tool_texts(r)[0] and review_cards(r) == []
    assert store_now().entry("meeting-notes")["version"] == 1


@pytest.mark.parametrize("name", ["files-read", "shell-run", "skill-load"])
def test_s17_a_builtin_tool_name_is_refused(tmp_path, monkeypatch, name):
    r = Rig2C(tmp_path, monkeypatch, [draft_call(skill_md(name)), text_response("끝")], answers=True)
    r.say("스킬을 만들어줘")
    assert "내장 도구" in tool_texts(r)[0] and review_cards(r) == [] and store_now().entry(name) is None
