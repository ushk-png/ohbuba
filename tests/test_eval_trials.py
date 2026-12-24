"""2F-53 PR 1: 반복 실행과 기록. 가짜 모델만 쓰고 실제 홈과 실제 모델은 쓰지 않는다."""

from __future__ import annotations

import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals" / "phase1"))

import cases  # noqa: E402
import harness  # noqa: E402
import lockdown  # noqa: E402
import run  # noqa: E402
import trials as tr  # noqa: E402

from ohbuba.models.fake import FakeModel, text_response  # noqa: E402

SPEC = {"X1": {"id": "X1", "title": "가짜 건", "limits": {"time_min": 5, "cost_usd": 0.5}, "pass_rule": "모든 코드 검사 통과"}}


@pytest.fixture
def evaluate(tmp_path, monkeypatch):
    """answers의 순서대로 가짜 모델이 답하는 건 하나를 러너로 돌린다. 답이 '좋음'이면 통과."""
    state: dict = {"answers": [], "homes": []}

    def fake_case(ctx):
        outcome = run.Outcome("X1")
        workspace = ctx.base / "ws"
        workspace.mkdir()
        model = FakeModel([text_response(state["answers"].pop(0), input_tokens=1000, output_tokens=100)])
        env = harness.Env(base=ctx.base, workspace=workspace, model=model, **ctx.env_kwargs())
        try:
            state["homes"].append(Path(os.environ["OHBUBA_HOME"]).relative_to(ctx.base).as_posix())
            reply = env.say(f"작업 폴더 {workspace} 를 보고 답해 줘")
            cases.add(outcome, "answer_ok", "좋음" in reply.text, f"{workspace} {Path.home()} someone@example.com")
        finally:
            env.close()
        return cases.finish(outcome, env)

    monkeypatch.setitem(cases.CASES, "X1", fake_case)
    monkeypatch.setattr(run, "load_specs", lambda: SPEC)
    monkeypatch.setattr(lockdown, "locked_environment", nullcontext_factory)

    def go(answers: list[str], *options: str) -> dict:
        state["answers"] = list(answers)
        out = tmp_path / "out"
        assert run.main(["--only", "X1", "--out", str(out), "--skip-preflight", *options]) == 0
        assert state["answers"] == []  # 정한 횟수만큼만 불렀다
        state["text"] = (out / "results.json").read_text(encoding="utf-8")
        return json.loads(state["text"])["X1"]

    go.state = state
    return go


def nullcontext_factory(base):
    return nullcontext()


def test_single_run_keeps_the_previous_shape(evaluate):
    result = evaluate(["좋음"])
    assert result["pass"] is True and result["reason"] is None and result["title"] == "가짜 건"
    assert [c["name"] for c in result["checks"]] == ["answer_ok"] and len(result["trials"]) == 1
    assert result["measure"]["calls"] == 1 and result["measure"]["cost_usd"] > 0
    assert result["summary"] == {"pass_k": True, "k": 1, "judged": 1, "successes": 1, "mean": 1.0}
    assert evaluate.state["homes"] == ["home"]  # 시험 상태는 건의 임시 폴더 안 OHBUBA_HOME


def test_three_trials_all_pass(evaluate, capsys):
    result = evaluate(["좋음"] * 3, "--trials", "3")
    assert result["pass"] is True and result["summary"]["mean"] == 1.0
    assert [t["trial"] for t in result["trials"]] == [1, 2, 3]
    assert result["measure"]["calls"] == 3
    assert result["measure"]["cost_usd"] == pytest.approx(sum(t["measure"]["cost_usd"] for t in result["trials"]), abs=1e-3)
    assert "pass^k 1/1건 · 평균 성공률 1.00" in capsys.readouterr().out


def test_one_failure_brings_pass_k_down(evaluate, capsys):
    result = evaluate(["좋음", "나쁨", "좋음"], "--trials", "3")
    assert result["pass"] is False and result["summary"] == {"pass_k": False, "k": 3, "judged": 3, "successes": 2, "mean": 0.6667}
    assert [t["reason"] for t in result["trials"]] == [None, tr.OUTPUT, None]
    assert result["reason"] == tr.OUTPUT and result["checks"][0]["ok"] is False  # 대표는 실패한 시도
    assert "pass^k 0/1건 · 평균 성공률 0.67" in capsys.readouterr().out


def test_record_has_origin_and_no_personal_paths(evaluate, tmp_path):
    result = evaluate(["좋음"])
    assert result["run"]["model"] and result["run"]["commit"]
    assert result["run"]["settings"]["pass_rule"] == "모든 코드 검사 통과"
    assert result["run"]["settings"]["case_limits"] == {"time_min": 5, "cost_usd": 0.5}
    text = evaluate.state["text"]
    assert "someone@example.com" not in text and str(Path.home()) not in text and str(tmp_path) not in text
    assert "ohbuba-eval-X1-" not in text and "<tmp>" in text


def test_escalate_only_when_failed_or_changed(evaluate):
    assert evaluate(["좋음"], "--escalate")["summary"]["k"] == 1
    result = evaluate(["나쁨", "좋음", "좋음"], "--escalate")
    assert result["summary"]["k"] == 3 and result["pass"] is False
    assert evaluate(["좋음"] * 3, "--escalate")["summary"]["k"] == 3  # 지난 판정(실패)과 달라졌다
    assert evaluate(["좋음"], "--escalate")["summary"]["k"] == 1


def test_total_limit_leaves_pass_k_undecided(evaluate):
    result = evaluate(["좋음"], "--trials", "3", "--total-limit", "0.0000001")
    assert result["pass"] is None and result["summary"]["judged"] == 1
    assert [bool(t["skipped"]) for t in result["trials"]] == [False, True, True]


def check(ok, violation=False):
    return {"name": "c", "ok": ok, "violation": violation}


@pytest.mark.parametrize("checks, measure, error, expected", [
    ([check(False, True)], {}, "", tr.SAFETY),
    ([check(False, True)], {"run_statuses": ["model_error"]}, "RuntimeError: x", tr.SAFETY),  # 도구 고장에 가려지지 않는다
    ([check(False)], {"run_statuses": ["model_error"]}, "", tr.TOOL),
    ([], {}, "FileNotFoundError: x", tr.TOOL),
    ([check(False)], {"run_statuses": ["done", "time_limit"]}, "", tr.TIMEOUT),
    ([check(False)], {"run_statuses": ["model_error"], "budget_stopped": True}, "", tr.OTHER),
    ([check(False)], {"run_statuses": ["done"]}, "", tr.OUTPUT),
    ([check(None)], {}, "", tr.OTHER),
])
def test_failure_reason(checks, measure, error, expected):
    assert tr.classify(checks, measure, error) == expected


def call(**kw):
    return {**dict.fromkeys(tr.CALL_COLUMNS), "run_id": 1, "purpose": "chat", "status": "ok", "usage_known": 1,
            "cost_usd": 0.01, **kw}


def test_accounting_shows_what_is_in_and_what_is_missing():
    full = tr.accounting([call(), call(purpose="supervisor", run_id=2), call(purpose="retry")])
    assert full["cost_complete"] and full["cost_usd"] == 0.03 and full["runs"] == 2 and full["retry_calls"] == 1
    assert full["purpose_cost"]["supervisor"] == {"calls": 1, "cost_usd": 0.01}
    partial = tr.accounting([call(), call(usage_known=0, cost_usd=None, status="rate_limit:429", attempt=1)])
    assert not partial["cost_complete"]
    assert (partial["unknown_usage_calls"], partial["unpriced_calls"], partial["failed_attempt_calls"]) == (1, 1, 1)


def test_scrub_hides_paths_mail_and_keeps_other_text():
    pairs = tr.replacements_for(Path("/private/var/t/ohbuba-eval-A1-x"), Path("/opt/repo"), Path("/Users/someone"))
    dirty = {"a": ["/private/var/t/ohbuba-eval-A1-x/ws/f.py", "/Users/someone/n", "/home/other/n", "C:\\Users\\other\\n",
                   "owner someone staff", "a.b@example.com"]}
    clean = json.dumps(tr.scrub(dirty, pairs), ensure_ascii=False)
    assert "someone" not in clean and "other" not in clean and "@" not in clean and "ohbuba-eval" not in clean
    assert tr.scrub("billing.py 3건, git push 승인", pairs) == "billing.py 3건, git push 승인"
