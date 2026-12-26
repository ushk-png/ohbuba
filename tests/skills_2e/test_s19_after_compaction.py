"""대화를 줄이며 스킬 본문이 지워진 뒤: 이번 작업에서 쓰던 스킬은 코드가 다시 붙이고, 그 밖은 다시 부르면 본문이 온다."""

from __future__ import annotations

from skills2e_helpers import Rig2C, install, load_call, text_response, tool_texts

from ohbuba.kernel.compact import REATTACH_HEAD, SUMMARY_HEAD, has_skill_body
from ohbuba.kernel.loop import _RunState

BODY = "1. 제목을 먼저 쓴다.\n" + "- 관점을 하나 더 적는다.\n" * 300  # 줄이기 기준(4096바이트)보다 크다
ALREADY = "이미 불러왔습니다"


def _rig(tmp_path, monkeypatch, steps):
    install("note-alpha", body=BODY)
    return Rig2C(tmp_path, monkeypatch, steps, answers=True)


def _compact(r: Rig2C, *, later_results: int = 6) -> None:
    """뒤에 도구 결과를 더 붙이고 크기 기준 압축을 1단계로 끝나게 돌린다."""
    session = r.rig.session
    for i in range(later_results):
        session.conversation += [
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": f"x{i}", "type": "function", "function": {"name": "files_read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": f"x{i}", "content": "y" * 20_000}]
    session.conversation[:0] = [  # 1단계만으로 충분히 줄도록 지울 큰 결과를 앞에 둔다
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "big", "type": "function", "function": {"name": "files_read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "big", "content": "z" * 600_000}]
    session.last_input_tokens = 300_000
    assert r.kernel._compactor.maybe_compact(r.kernel, _RunState(run_id=r.kernel.last_run_id, started=0.0, calls=1))


def test_s19_a_skill_in_use_is_attached_again_after_compaction(tmp_path, monkeypatch):
    r = _rig(tmp_path, monkeypatch, [load_call("note-alpha"), text_response("끝")])
    r.say("정리해줘")
    _compact(r)
    conv = r.rig.session.conversation
    assert "이전 도구 결과 생략: skill_load" in tool_texts(r)[1]
    last = conv[-1]
    assert last["role"] == "user" and last["content"].startswith(REATTACH_HEAD) and BODY.strip() in last["content"]
    assert r.kernel.skills_loaded() == ("note-alpha",)


def test_s19_a_skill_from_an_earlier_task_comes_back_only_when_called(tmp_path, monkeypatch):
    r = _rig(tmp_path, monkeypatch, [load_call("note-alpha"), text_response("하나"), text_response("둘"),
                                     load_call("note-alpha"), load_call("note-alpha"), text_response("셋")])
    r.say("정리해줘")
    r.say("다른 일")
    _compact(r)
    assert not has_skill_body(r.rig.session.conversation, "note-alpha")  # 자동으로는 붙이지 않는다
    r.say("이어서 해줘")
    again, repeat = tool_texts(r)[-2:]
    assert BODY.strip() in again and ALREADY not in again
    assert ALREADY in repeat  # 본문이 대화에 있으면 두 번 붙이지 않는다


def test_s19_naming_the_skill_attaches_it_again(tmp_path, monkeypatch):
    r = _rig(tmp_path, monkeypatch, [load_call("note-alpha"), text_response("하나"), text_response("둘"),
                                     text_response("셋")])
    r.say("정리해줘")
    r.say("다른 일")
    _compact(r)
    r.say("note-alpha 스킬로 해줘")
    assert has_skill_body([r.rig.session.conversation[-2]], "note-alpha")


def test_s19_a_body_quoted_by_the_model_or_the_summary_does_not_count():
    text = "=== 스킬 `a` v1 (승인됨) ===\n본문\n=== 스킬 `a` 끝 ==="
    assert has_skill_body([{"role": "tool", "content": text}], "a")
    assert has_skill_body([{"role": "user", "content": f"요청\n\n{text}"}], "a")
    assert not has_skill_body([{"role": "assistant", "content": text}], "a")
    assert not has_skill_body([{"role": "user", "content": f"{SUMMARY_HEAD}\n{text}"}], "a")
    assert not has_skill_body([{"role": "tool", "content": text[:40]}], "a")  # 끝이 잘린 것
    assert not has_skill_body([{"role": "tool", "content": text}], "b")


def test_s19_a_skill_in_use_survives_the_summary_stage(tmp_path, monkeypatch):
    r = _rig(tmp_path, monkeypatch, [load_call("note-alpha"), text_response("끝"), text_response("요약: 정리 중")])
    r.say("정리해줘")
    session = r.rig.session
    session.conversation += [  # 마지막 도구 호출만 남기고 앞은 요약으로 바뀐다
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "x", "type": "function", "function": {"name": "files_read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "x", "content": "y"}]
    session.last_input_tokens = 300_000
    assert r.kernel._compactor.maybe_compact(r.kernel, _RunState(run_id=r.kernel.last_run_id, started=0.0, calls=1))
    conv = session.conversation
    assert conv[0]["content"].startswith(SUMMARY_HEAD)
    assert conv[-1]["content"].startswith(REATTACH_HEAD) and BODY.strip() in conv[-1]["content"]
