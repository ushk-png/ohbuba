"""2F-19: 조사 도구의 서로 다른 인자 연속 호출은 반복이 아니다. 계획 상한은 작업이 충분히 진행된 뒤의 수정을 막지 않는다."""

from __future__ import annotations

from ohbuba.kernel import limitreview as lr


def _steps(name, keys):
    return [lr.Step(name, k, True, progress="new_info", ts=1.0, result_digest=f"d{k}") for k in keys]


def test_research_tools_with_different_args_are_not_a_repeat():
    assert lr.max_consecutive_tool(_steps("web_fetch", [f"u{i}" for i in range(12)]))[1] == 1


def test_research_tools_with_same_args_still_count():
    assert lr.max_consecutive_tool(_steps("web_fetch", ["u"] * 6))[1] == 6


def test_other_tools_still_count_by_name():
    # 2F-30(사용자 승인): 조사 도구가 아닌 도구도 인자·결과가 바뀌면 반복으로 세지 않는다
    assert lr.max_consecutive_tool(_steps("shell_run", [f"c{i}" for i in range(5)]))[1] == 1


def test_other_tools_with_same_args_and_result_still_count():
    same = [lr.Step("shell_run", "c", True, ts=1.0, result_digest="d") for _ in range(5)]
    assert lr.max_consecutive_tool(same) == ("shell_run", 5)


def test_plan_cap_allows_revision_after_enough_work(tmp_path):
    from fakes import make_rig
    from ohbuba.kernel.loop import PLAN_REVISE_GAP_TOKENS
    from ohbuba.models.fake import text_response
    rig = make_rig(tmp_path, [text_response("x")])
    k = rig.kernel
    k._run = type("R", (), {"run_id": 1})()
    cap = k._config.limit("plan_max_tokens")
    k._observer.run_tokens = lambda _rid: cap + 10
    from ohbuba.kernel.loop import _Actions as A  # noqa: PLC0415
    a = A(k)
    k._plan_token_mark = cap - 10  # 직전에 계획을 저장함: 상한을 넘었고 작업이 거의 없다
    assert a.plan_blocked_reason()
    k._plan_token_mark = cap + 10 - PLAN_REVISE_GAP_TOKENS  # 그 뒤로 충분히 작업했다
    assert a.plan_blocked_reason() is None


def test_skill_import_is_a_deferred_spoken_command_and_path_must_be_in_the_message():
    from ohbuba import command_registry as reg
    from ohbuba.tools.ohbuba_command import STORED_TEXT
    cmd = next(c for c in reg.COMMANDS if c.name == "스킬 가져오기")
    assert cmd.defer and not cmd.remote_ok and cmd.line == "/스킬 가져오기 {path}"
    assert STORED_TEXT["스킬 가져오기"] == ("path",)  # 경로가 사용자 메시지에 그대로 없으면 카드로 확인한다


def _skill(root, name):
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: 시험용 스킬 설명\nsummary: 시험\n---\n\n본문\n", encoding="utf-8")


def test_import_by_skill_name_uses_import_dir_then_workspace_skill_pack(tmp_path):
    import pytest

    from ohbuba.errors import ToolError
    from ohbuba.skills.store import SkillSettings, SkillStore
    pack, ws = tmp_path / "pack", tmp_path / "ws"
    _skill(pack, "alpha-skill")
    _skill(ws / "skill-pack", "beta-skill")
    store = SkillStore(tmp_path / "home", SkillSettings(import_dir=str(pack)))
    assert store.import_path("alpha-skill", cwd=ws).meta["name"] == "alpha-skill"
    assert store.import_path("beta-skill", cwd=ws).meta["name"] == "beta-skill"
    with pytest.raises(ToolError, match="찾지 못했습니다"):
        store.import_path("none-skill", cwd=ws)
