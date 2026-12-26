"""감독관 개선 11-1: 후보 신호 수집, 묶기, 효과 판정, 장부 형식. 가짜 모델, 임시 HOME(conftest)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import ohbuba_home
from ohbuba.gateway.web.run import improve_api
from ohbuba.models.fake import text_response, tool_response
from ohbuba.supervisor import cases
from ohbuba.supervisor import improve_ledger as il


def _sig(run_id, kind, date="2026-12-01"):
    return {"date": date, "run_id": run_id, "kind": kind}


def _ev(event, **data):
    return (event, json.dumps(data))


# ---------------------------------------------------------------- 수집
def test_signals_from_run_records_one_line_per_kind():
    events = [_ev("meta_signal", kind="same_error"), _ev("meta_card", kind="same_error"), _ev("meta_card", kind="verify"),
              _ev("stop_reason", code="user_stop")]
    rows = il.signals_of(7, "2026-12-01", events, ["사용자가 거절함: 푸시"], "stopped")
    assert [r["kind"] for r in rows] == ["same_error", "verify", "user_stop", "card_denied"]
    assert all(not il.signal_problems(r) for r in rows)


def test_signals_ignore_automatic_denials_and_other_stops():
    events = [_ev("meta_signal", kind="nope"), _ev("stop_reason", code="step_limit"), ("meta_signal", "깨진 글")]
    denials = ["응답 없음(시간 초과, 안전하게 거절 처리): x", "자동 규칙: 보호 경로", "사용자가 카드의 다른 선택지를 고름: 지금 실행"]
    assert il.signals_of(7, "2026-12-01", events, denials, "stopped") == []


def test_batch_card_timeout_is_not_a_user_denial():
    line = ["사용자가 묶음 카드를 거절함(3건)"]
    assert [r["kind"] for r in il.signals_of(1, "2026-12-01", [], line, "answered")] == ["card_denied"]
    assert il.signals_of(1, "2026-12-01", [("approval_timeout", "")], line, "answered") == []


def test_interrupted_run_is_a_user_stop():
    assert [r["kind"] for r in il.signals_of(1, "2026-12-01", [], [], "interrupted")] == ["user_stop"]


def test_add_signals_replaces_the_same_run_and_rejects_free_text(tmp_path):
    path = tmp_path / "s.jsonl"
    il.add_signals(path, 1, [_sig(1, "same_call")])
    il.add_signals(path, 1, [_sig(1, "same_call")])
    il.add_signals(path, 2, [_sig(2, "verify")])
    assert [r["run_id"] for r in il.load(path)] == [1, 2]
    with pytest.raises(ValueError):
        il.add_signals(path, 3, [{**_sig(3, "same_call"), "note": "파일 내용"}])
    with pytest.raises(ValueError):
        il.add_signals(path, 3, [_sig(3, "rm -rf")])


# ---------------------------------------------------------------- 묶기
def test_code_signal_needs_three_distinct_runs():
    two = [_sig(1, "same_call"), _sig(2, "same_call"), _sig(2, "same_call")]
    assert il.group(two) == []
    [found] = il.group([*two, _sig(3, "same_call", "2026-12-05")])
    assert (found["kind"], found["source"], found["runs"], found["last_date"]) == ("same_call", "code", [1, 2, 3], "2026-12-05")


def test_user_signal_needs_one_run_and_goes_first():
    signals = [*(_sig(i, "same_call") for i in (1, 2, 3)), _sig(4, "card_denied")]
    assert [c["kind"] for c in il.group(signals)] == ["card_denied", "same_call"]


def test_real_case_makes_a_user_candidate_and_irrelevant_mark_removes_a_run():
    [found] = il.group([], [{"signal": "plan_stall", "run_id": 9, "date": "2026-12-02"}])
    assert (found["source"], found["real_cases"], found["runs"]) == ("user", 1, [9])
    three = [_sig(i, "same_call") for i in (1, 2, 3)]
    assert il.group(three, irrelevant=[(2, "same_call")]) == []


def test_group_returns_top_three():
    kinds = ["same_call", "same_error", "plan_stall", "no_progress"]
    signals = [_sig(i, k) for n, k in enumerate(kinds) for i in range(3 + n)]
    assert [c["kind"] for c in il.group(signals)] == ["no_progress", "plan_stall", "same_error"]


# ---------------------------------------------------------------- 효과 판정
def _metric(baseline, lower=True):
    return {"name": "m", "baseline": baseline, "lower_is_better": lower}


@pytest.mark.parametrize(("expected", "after", "balance", "balance_after", "verdict"), [
    (_metric(2.0), [1, 1, 0], None, [], il.KEEP),
    (_metric(2.0), [2, 2, 2], None, [], il.NO_EFFECT),
    (_metric(2.0), [3, 3, 3], None, [], il.NO_EFFECT),
    (_metric(2.0), [1, 1], None, [], il.UNDECIDED),
    (_metric(2.0), [1, 1, None], None, [], il.UNDECIDED),
    (_metric(None), [1, 1, 1], None, [], il.UNDECIDED),
    (_metric(2.0), [1, 1, 1], _metric(0.8, lower=False), [0.5, 0.5, 0.5], il.SIDE_EFFECT),
    (_metric(2.0), [1, 1, 1], _metric(0.8, lower=False), [0.8, 0.8, 0.8], il.KEEP),
    (_metric(2.0), [1, 1, 1], _metric(0.8, lower=False), [0.9], il.UNDECIDED),
])
def test_judge_effect(expected, after, balance, balance_after, verdict):
    assert il.judge_effect(expected, after, balance, balance_after) == verdict


# ---------------------------------------------------------------- 장부
def _entry(**over):
    return {"number": 0, "kind": "same_call", "runs": [1, 2, 3], "means": "memo", "approved": "2026-12-26", "ref": "",
            "expected": _metric(2.0), "balance": None, "applied_run": 3, "previous": None, "confounded": False,
            "verdict": None, **over}


def test_ledger_entry_numbers_and_replaces(tmp_path):
    path = tmp_path / "l.jsonl"
    assert il.save_entry(path, _entry()) == 1
    assert il.save_entry(path, _entry()) == 2
    il.save_entry(path, _entry(number=1, verdict=il.KEEP))
    assert {r["number"]: r["verdict"] for r in il.load(path)} == {1: il.KEEP, 2: None}


@pytest.mark.parametrize("over", [{"means": "shell"}, {"ref": "~/a 비밀"}, {"verdict": "좋음"}, {"extra": 1},
                                  {"expected": {"name": "m"}}])
def test_ledger_rejects_bad_entries(tmp_path, over):
    with pytest.raises(ValueError):
        il.save_entry(tmp_path / "l.jsonl", _entry(**over))


# ---------------------------------------------------------------- 커널 연결과 화면 자료
def test_kernel_records_a_denied_card_after_the_run(tmp_path):
    push = tool_response(("shell_run", {"command": "git push origin main"}))
    rig = make_rig(tmp_path, [push, text_response("끝")], approver=ScriptedApprover(False))
    rig.kernel.handle("푸시해 줘")
    path = il.signals_path(ohbuba_home())
    assert [r["kind"] for r in il.load(path)] == ["card_denied"]
    status, body = improve_api(rig.kernel, "list", {})
    assert status == 200 and [c["kind"] for c in body["candidates"]] == ["card_denied"] and body["ledger"] == []


def test_record_failure_does_not_reach_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(il, "add_signals", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    rig = make_rig(tmp_path, [text_response("끝")])
    rig.kernel.handle("안녕")
    assert any(e["kind"] == "improve_error" for e in rig.observer.rows("events"))


def test_screen_data_skips_runs_marked_irrelevant(tmp_path):
    path = il.signals_path(ohbuba_home())
    for run_id in (1, 2, 3):
        il.add_signals(path, run_id, [_sig(run_id, "same_call")])
    marks = [{"run_id": 1, "kind": "same_call", "mark": cases.IRRELEVANT}]
    kernel = SimpleNamespace(_observer=SimpleNamespace(rows=lambda table: marks))
    assert improve_api(kernel, "list", {})[1]["candidates"] == []
