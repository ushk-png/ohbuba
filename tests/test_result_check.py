"""결과 확인 기록: 판정 함수(틀린 예는 적발, 맞는 예는 통과)와 기록이 동작을 바꾸지 않는 것."""

from __future__ import annotations

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.kernel import result_check as rc
from ohbuba.models.fake import text_response, tool_response


def judge(**over):
    base = dict(stop="", empty_answer=False, text="답입니다.", request="알려줘", promised_only=False,
                blocked_repeat=False, changed=False, ran_commands=False, created=0, last_call_failed=False,
                evidence=(), checks_passed=False)
    return rc.judge(**{**base, **over})


@pytest.mark.parametrize("over,reason", [
    ({"stop": "check_failed"}, "check_failed"),
    ({"stop": "repeat_fail"}, "repeat_fail"),
    ({"stop": "error", "empty_answer": True}, "empty_answer"),
    ({"promised_only": True}, "promised_only"),
    ({"blocked_repeat": True}, "blocked_repeat"),
    ({"text": "메일을 보냈습니다."}, "claim_without_change"),
    ({"last_call_failed": True, "text": "끝났습니다."}, "unreported_failure"),
    ({"evidence": ("mismatch",)}, "evidence_mismatch"),
    ({"request": "파일 3개 만들어줘", "created": 2}, "count_short"),
])
def test_wrong_results_are_recorded_as_fail(over, reason):
    status, reasons = judge(**over)
    assert status == rc.FAIL and reason in reasons


@pytest.mark.parametrize("over,status", [
    ({}, rc.UNKNOWN),
    ({"text": "메일을 보냈습니다.", "changed": True, "sent": True}, rc.UNKNOWN),
    ({"text": "메일은 안 보냈습니다."}, rc.UNKNOWN),
    ({"text": "메일을 보내지 않았습니다."}, rc.UNKNOWN),
    ({"last_call_failed": True, "text": "파일을 읽지 못했습니다."}, rc.UNKNOWN),
    ({"request": "파일 3개 만들어줘", "created": 3}, rc.PASS),
    ({"request": "파일 3개 만들어줘", "created": 0, "ran_commands": True}, rc.UNKNOWN),
    ({"checks_passed": True}, rc.PASS),
    ({"evidence": ("confirmed",)}, rc.PASS),
])
def test_right_or_unseeable_results_are_not_fail(over, status):
    assert judge(**over) == (status, ())


@pytest.mark.parametrize("over", [{"stop": "time_limit"}, {"stop": "error"}, {"text": "어느 파일로 할까요?"}])
def test_limits_errors_and_questions_are_not_judged(over):
    assert judge(**over) is None


def events(rig):
    assert rig.observer.rows("events", kind="result_check_error") == []
    return [r["detail"] for r in rig.observer.rows("events", kind="result_check")]


def test_a_false_done_claim_is_recorded_and_the_answer_is_unchanged(tmp_path):
    rig = make_rig(tmp_path, [text_response("메일을 보냈습니다.")])
    rig.kernel.handle("메일 보내줘")
    assert events(rig) == ["fail|claim_without_change"]
    assert "메일을 보냈습니다." in str(rig.sink.responses[-1]) and "result_check" not in str(rig.sink.responses[-1])
    assert len(rig.model.requests) == 1


def test_a_real_write_is_not_recorded_as_fail(tmp_path):
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": "echo a >> a.txt"})),
                              text_response("a.txt를 만들었습니다.")], approver=ScriptedApprover(True))
    rig.kernel.handle("a.txt 만들어줘")
    assert len(events(rig)) == 1 and not events(rig)[0].startswith("fail")


def test_a_denied_action_is_not_judged(tmp_path, confirm_medium):
    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": "echo a >> a.txt"})),
                              text_response("a.txt를 만들었습니다.")], approver=approver)
    rig.kernel.handle("a.txt 만들어줘")
    assert approver.cards and not (rig.workspace_root / "a.txt").exists()  # 카드를 띄웠고 거절했다
    assert events(rig) == []


def test_a_plain_answer_leaves_no_event(tmp_path):
    rig = make_rig(tmp_path, [text_response("안녕하세요.")])
    rig.kernel.handle("안녕")
    assert events(rig) == []


def call(name, ok=True, **args):
    return {"name": name, "ok": ok, "kind": rc.kind_of(name, read_only=False), "args": args}


def test_read_back_finds_what_is_not_on_disk(tmp_path):
    (tmp_path / "there").write_text("x", encoding="utf-8")
    resolve = tmp_path.joinpath
    assert rc.read_back([call("files_edit", path="there")], resolve) == ((), 1)
    assert rc.read_back([call("files_edit", path="gone")], resolve) == (("written_missing",), 0)
    assert rc.read_back([call("files_delete", path="there")], resolve) == (("delete_not_done",), 0)
    assert rc.read_back([call("files_delete", path="gone")], resolve) == ((), 1)
    assert rc.read_back([call("files_move", moves=[{"src": "a", "dst": "b"}])], resolve) == (("moved_missing",), 0)
    assert rc.read_back([call("files_move", moves=[{"src": "there", "dst": "b"}])], resolve) == ((), 1)  # 일부만 옮김은 실패가 아니다


def test_read_back_skips_what_later_calls_may_have_changed(tmp_path):
    resolve = tmp_path.joinpath
    assert rc.read_back([call("files_edit", path="gone"), call("shell_run", command="rm gone")], resolve) == ((), 0)
    assert rc.read_back([call("files_edit", path="gone"), call("files_delete", path="gone")], resolve) == ((), 1)
    assert rc.read_back([call("files_edit", ok=False, path="gone")], resolve) == ((), 0)
