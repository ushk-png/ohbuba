"""작업 설계서 5단계 (나): 신호 순서, 유형 전환, 계획 신호, 압축 뒤 붙이기, 스킬 중 실패 세기."""

from __future__ import annotations

from pathlib import Path

import pytest

from ohbuba.kernel import intent_hooks, signal_hooks
from ohbuba.models.fake import text_response, tool_response
from test_task_flow_step5c import _make_kernel

ON = {"signals": {"enabled": True}}


def _kernel(tmp_path: Path, responses, cfg=ON):
    kernel, sink, work, _home, obs = _make_kernel(tmp_path, responses, raw_cfg=cfg)
    for i in range(14):
        (work / f"f{i}.txt").write_text(f"내용 {i}\n", encoding="utf-8")
    return kernel, sink, work, obs


def _notes(kernel, needle):
    return [m for m in kernel._session.conversation if m["role"] == "user" and needle in str(m.get("content"))]


def _record(type_name, relation="새 일", fix=None):
    item = {"goal": "일 하나", "type": type_name, **({"fix_item": fix} if fix else {})}
    return tool_response(("intent_set", {"relation": relation, "items": [item], "guesses": []}))


def _reads(n):
    return [tool_response(("files_read", {"path": f"f{i}.txt"})) for i in range(n)]


# ------------------------------------------------------------------ 계획 신호
def test_short_work_gets_no_plan_notice(tmp_path):
    kernel, *_ = _kernel(tmp_path, [*_reads(3), text_response("끝")])
    kernel.handle("읽어 줘")
    assert not _notes(kernel, "plan_set으로")


@pytest.mark.parametrize("cfg,expected", [(ON, 1), (None, 0)])
def test_long_work_is_asked_for_a_plan(tmp_path, cfg, expected):
    kernel, *_ = _kernel(tmp_path, [*_reads(12), text_response("끝")], cfg)
    kernel.handle("읽어 줘")
    assert len(_notes(kernel, "plan_set으로")) == expected


# ------------------------------------------------------------------ 정체
def test_reads_with_nothing_new_are_told_to_wrap_up(tmp_path):
    same = tool_response(("files_read", {"path": "f0.txt"}))
    kernel, *_ = _kernel(tmp_path, [*_reads(5), same, same, same, same, same, text_response("끝")])
    kernel.handle("읽어 줘")
    assert _notes(kernel, "지금 있는 것으로 정리")


def test_many_new_reads_alone_are_not_a_stall(tmp_path):
    kernel, *_ = _kernel(tmp_path, [*_reads(10), text_response("끝")])
    kernel.handle("읽어 줘")
    assert not _notes(kernel, "지금 있는 것으로 정리")


# ------------------------------------------------------------------ 유형 전환
def _switching(tmp_path, types, cfg):
    steps = [_record(types[0])]
    for new in types[1:]:
        steps += [tool_response(("files_read", {"path": "f0.txt"})), _record(new, "정정", 1)]
    steps += [tool_response(("files_read", {"path": "f1.txt"})), text_response("끝")]
    kernel, *_ = _kernel(tmp_path, steps, cfg)
    kernel.handle("해 줘")
    return kernel


def test_switches_are_announced_twice_then_the_user_is_asked(tmp_path):
    kernel = _switching(tmp_path, ["조사·비교", "고치기", "만들기", "판단·검토"], {**ON, "methods": {"enabled": True}})
    assert len(_notes(kernel, "이전 방법 끝")) == 2
    assert _notes(kernel, "방법 고르기")
    assert intent_hooks.items(kernel).active()[0].shown_type == 6  # 세 번째는 바꾸지 않는다(만들기 그대로)


def test_no_switch_notice_when_the_method_table_is_off(tmp_path):
    kernel = _switching(tmp_path, ["조사·비교", "고치기"], ON)
    assert not _notes(kernel, "이전 방법 끝")


# ------------------------------------------------------------------ 순서: 한 번에 하나
def test_only_one_action_per_call_and_the_held_one_comes_next(tmp_path):
    kernel, *_ = _kernel(tmp_path, [text_response("끝")])
    kernel.handle("안녕")
    from ohbuba.kernel.loop import _RunState
    run = _RunState(run_id=1, started=kernel._clock.monotonic())
    run.signal.reads, run.signal.fresh = 9, [False] * 9
    run.tool_uses = 20
    before = len(kernel._session.conversation)
    assert signal_hooks.take(kernel, run, ["same_error"]) == ["same_error"]  # 오류 반복이 먼저
    assert len(kernel._session.conversation) == before
    assert signal_hooks.take(kernel, run, []) == []
    assert "정리하세요" in kernel._session.conversation[-1]["content"]  # 그다음 정체
    assert signal_hooks.take(kernel, run, []) == []
    assert "plan_set" in kernel._session.conversation[-1]["content"]  # 그다음 계획


# ------------------------------------------------------------------ 압축 뒤
def test_bans_midrun_words_and_failures_are_carried_after_compaction(tmp_path):
    kernel, *_ = _kernel(tmp_path, [_record("고치기"), text_response("끝")])
    kernel.handle("f0.txt는 고치지 마. 나머지를 고쳐 줘")
    from ohbuba.kernel.loop import _RunState
    run = _RunState(run_id=1, started=kernel._clock.monotonic())
    kernel._session.midrun_texts.append("로그도 남겨 줘 password=hunter2secret")
    signal_hooks.after_tool(kernel, run, "shell_run", {"command": "pytest -q"}, "\n".join(f"줄 {i}" for i in range(30)),
                            ok=False, wrote=False)
    signal_hooks.after_compaction(kernel, run)
    text = kernel._session.conversation[-1]["content"]
    assert "f0.txt" in text and "로그도 남겨 줘" in text and "pytest -q" in text
    assert "줄 29" in text and "줄 14" not in text and "hunter2secret" not in text


# ------------------------------------------------------------------ 스킬 중
def _check(kernel, run, *, ok, edited=False):
    if edited:
        signal_hooks.after_tool(kernel, run, "files_edit", {"path": "a.py"}, "", ok=True, wrote=True)
    signal_hooks.after_tool(kernel, run, "shell_run", {"command": "pytest  -q ./tests"}, "1 failed", ok=ok, wrote=False)


def test_skill_stops_after_two_failed_fixes_but_not_on_the_first_reproduction(tmp_path):
    kernel, *_ = _kernel(tmp_path, [text_response("끝")])
    kernel.handle("안녕")
    kernel._session.task_skills.append("demo")
    from ohbuba.kernel.loop import _RunState
    run = _RunState(run_id=1, started=kernel._clock.monotonic())
    _check(kernel, run, ok=False)  # 처음 재현
    _check(kernel, run, ok=False, edited=True)
    assert not run.signal.skill_stopped
    _check(kernel, run, ok=False, edited=True)
    assert run.signal.skill_stopped
    tool = kernel._tools.get("files_edit")
    assert "스킬" in signal_hooks.before_tool(kernel, run, "files_edit", {}, tool)
    assert signal_hooks.before_tool(kernel, run, "files_read", {}, kernel._tools.get("files_read")) is None


def test_passing_resets_and_lookup_commands_do_not_count(tmp_path):
    kernel, *_ = _kernel(tmp_path, [text_response("끝")])
    kernel.handle("안녕")
    kernel._session.task_skills.append("demo")
    from ohbuba.kernel.loop import _RunState
    run = _RunState(run_id=1, started=kernel._clock.monotonic())
    for _ in range(4):
        signal_hooks.after_tool(kernel, run, "files_edit", {"path": "a.py"}, "", ok=True, wrote=True)
        signal_hooks.after_tool(kernel, run, "shell_run", {"command": "grep x a.py"}, "", ok=False, wrote=False)
    _check(kernel, run, ok=False)
    _check(kernel, run, ok=False, edited=True)
    _check(kernel, run, ok=True, edited=True)
    _check(kernel, run, ok=False, edited=True)
    assert not run.signal.skill_stopped
