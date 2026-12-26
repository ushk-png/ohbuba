"""추론 강도 확인 스크립트(scripts/reasoning_effort_check.py) 시험: 호출 순서, 비용 상한, 판정. 모델 호출 없음."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))

import reasoning_effort_check as check  # noqa: E402
from ohbuba.errors import ModelError  # noqa: E402
from ohbuba.models.fake import FakeModel, text_response  # noqa: E402


def answer(*, output=10, cached=0, reasoning=None, inp=5000):
    return text_response("80", input_tokens=inp, output_tokens=output, cached_tokens=cached, reasoning_tokens=reasoning)


def run(steps, **kw):
    model = FakeModel(steps)
    return model, check.run_calls(model, check.build_prefix(), pause_sec=0, **kw)


def test_four_calls_send_the_same_input_with_only_the_effort_changed():
    model, records = run([answer() for _ in range(4)])
    assert [r.reasoning_effort for r in model.requests] == ["high", "high", "low", "low"]
    first = model.requests[0]
    assert all(r.messages == first.messages and r.conv_id == first.conv_id and not r.tools and not r.web_search
               for r in model.requests)
    assert check.estimate_tokens(first.messages[0]["content"]) >= check.MIN_PREFIX_TOKENS
    assert check.judge(records)["네 호출 모두 오류 없음"] == "통과"


def test_an_error_stops_the_remaining_calls_and_keeps_effort_closed():
    def fail(request):
        raise ModelError("거절", "HTTP 400", "멈춤")

    model, records = run([answer(reasoning=900), answer(), fail])
    assert len(model.requests) == 3 and "HTTP 400" in records[2]["error"] and records[3]["skipped"]
    verdicts = check.judge(records)
    assert verdicts["네 호출 모두 오류 없음"] == "실패" and verdicts["강도 선택"] == "닫은 채로 둠"


def test_the_cost_cap_stops_before_the_next_call():
    model, records = run([answer(output=60_000) for _ in range(4)])  # 첫 호출만으로 약 $0.37
    assert len(model.requests) == 1 and all("상한" in r["skipped"] for r in records[1:])
    assert check.judge(records)["네 호출 모두 오류 없음"] == "못 돌림"
    assert run([], cap=0.001)[1][0]["skipped"]  # 첫 호출도 상한을 넘을 것 같으면 부르지 않는다


def test_an_unknown_cost_stops_the_remaining_calls():
    model, records = run([answer(output=None), answer()])
    assert len(model.requests) == 1 and "비용을 알 수 없어" in records[1]["skipped"]


def records(reasoning, cached):
    return [{"call": c, "effort": e, "finish": "stop", "reasoning_tokens": r, "cached_tokens": h}
            for (c, e), r, h in zip(check.CALLS, reasoning, cached, strict=True)]


def test_judge_effort():
    assert check.judge(records([900, 900, 100, 100], [0] * 4))["강도 선택"] == "열 수 있음"
    same = check.judge(records([900, 900, 900, 900], [0] * 4))
    assert same["low의 추론 토큰"] == "c가 a보다 적지 않음" and same["강도 선택"] == "닫은 채로 둠"
    unknown = check.judge(records([None] * 4, [0] * 4))
    assert unknown["low의 추론 토큰"] == "알 수 없음" and unknown["강도 선택"] == "판정 못 함"


def test_judge_cache_only_when_the_baseline_hit():
    assert check.judge(records([None] * 4, [0, 0, 4000, 4000]))["캐시"] == "캐시 판정 불가"
    assert check.judge(records([None] * 4, [0, None, 4000, 0]))["캐시"] == "캐시 판정 불가"
    assert check.judge(records([None] * 4, [0, 4000, 4000, 0]))["캐시"] == "강도를 바꿔도 적중 유지"
    assert check.judge(records([None] * 4, [0, 4000, 0, 0]))["캐시"] == "강도를 바꾸자 적중 0"
    assert check.judge(records([None] * 4, [0, 4000, None, 0]))["캐시"] == "알 수 없음"


def test_without_run_the_script_only_prints_the_plan(capsys):
    assert check.main([]) == 0
    out = capsys.readouterr().out
    assert "모델을 부르지 않았습니다" in out and "$0.30" in out


def test_run_writes_the_result_without_touching_a_real_model(tmp_path, monkeypatch, capsys):
    import harness

    monkeypatch.setattr(harness, "real_model", lambda: FakeModel([answer(reasoning=r) for r in (900, 900, 100, 100)]))
    monkeypatch.setattr(check.time, "sleep", lambda seconds: None)
    assert check.main(["--run", "--out", str(tmp_path)]) == 0
    saved = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert [c["answer"] for c in saved["calls"]] == ["80"] * 4 and saved["verdicts"]["강도 선택"] == "열 수 있음"
    assert "합계 환산 비용" in capsys.readouterr().out
