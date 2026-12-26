"""추론 강도 시험 스크립트(scripts/effort_probe.py): 호출 순서, 강도 값, 비용 상한 중단, 결과 표. 모델 호출 없음."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))

import effort_probe as probe  # noqa: E402
from ohbuba.models.base import ModelResponse, Usage  # noqa: E402
from ohbuba.models.fake import FakeModel, text_response, tool_response  # noqa: E402

REASONING = {"type": "reasoning", "encrypted_content": "x"}


def answer(*, output=10, cached=0, reasoning=5, inp=5000):
    return ModelResponse(text="80", usage=Usage(inp, output, cached, None, reasoning), finish_reason="stop",
                         reasoning_items=(REASONING,))


def task_steps(value: str):
    reads = tool_response(*[("files_read", {"path": f"{n}.txt"}) for n in "abc"], reasoning_tokens=20)
    write = tool_response(("files_edit", {"path": "answer.txt", "start_line": 1, "end_line": 0, "old_text": "",
                                          "new_text": value}), reasoning_tokens=40)
    return [reads, write, text_response("answer.txt에 썼습니다.", reasoning_tokens=30)]


def test_cache_probe_keeps_each_column_in_one_conversation_and_sends_the_effort_per_call():
    model = FakeModel([answer() for _ in range(8)])
    rows = probe.run_cache_probe(model, probe.Meter(), pause_sec=0)
    assert [r["label"] for r in rows] == ["C1", "C2", "C3", "C4", "S1", "S2", "S3", "S4"]
    assert [r.reasoning_effort for r in model.requests] == ["low"] * 6 + ["medium"] * 2
    control, change = model.requests[:4], model.requests[4:]
    for column in (control, change):
        assert len({r.conv_id for r in column}) == 1 and len({r.messages[0]["content"] for r in column}) == 1
        for before, after in zip(column, column[1:], strict=False):  # 앞 호출에 응답(추론 포함)과 새 질문만 덧붙는다
            assert after.messages[:len(before.messages)] == before.messages
            assert after.messages[len(before.messages)]["x_reasoning"] == [REASONING]
    assert control[0].conv_id != change[0].conv_id
    assert control[0].messages[0]["content"] != change[0].messages[0]["content"]
    assert [r.messages[-1]["content"] for r in control] == [r.messages[-1]["content"] for r in change]
    text = control[0].messages[0]["content"]
    assert probe.estimate_messages_tokens([{"content": text}]) >= probe.MIN_PREFIX_TOKENS
    assert len(set(text.splitlines())) == len(text.splitlines())


def test_no_call_is_made_when_the_projection_passes_the_cap():
    model = FakeModel([])
    meter = probe.Meter(cap=0.001)
    assert probe.run_cache_probe(model, meter, pause_sec=0) == [] and model.requests == []
    assert "상한" in meter.stopped


def test_spent_cost_stops_the_next_call_and_both_tasks(tmp_path):
    model = FakeModel([answer(output=60_000)])  # 첫 호출이 상한 대부분을 쓴다
    meter = probe.Meter(cap=0.40)
    part1, part2 = probe.run_all(model, meter, tmp_path, pause_sec=0)
    assert len(model.requests) == 1 and len(part1) == 1 and "상한" in meter.stopped
    assert [r["condition"] for r in part2] == ["A", "B"] and all("상한" in r["failed"] for r in part2)
    table = probe.render(part1, part2, meter)
    assert "못 돌림" in table and "중단:" in table


@pytest.mark.parametrize("missing", ["output", "input"])
def test_unknown_cost_stops_and_is_shown_as_unknown(missing):
    usage = Usage(None if missing == "input" else 5000, None if missing == "output" else 10, 0, None, None)
    model = FakeModel([ModelResponse(text="1", usage=usage, finish_reason="stop")])
    meter = probe.Meter()
    rows = probe.run_cache_probe(model, meter, pause_sec=0)
    assert len(model.requests) == 1 and rows[0]["cost_usd"] is None and "알 수 없" in meter.stopped
    assert "모름" in probe.render(rows, [], meter)


def test_the_time_limit_stops_new_calls():
    ticks = iter([0.0, probe.TIME_LIMIT_SEC + 1.0])
    meter = probe.Meter(clock=lambda: next(ticks))
    assert probe.run_cache_probe(FakeModel([]), meter, pause_sec=0) == [] and "시간" in meter.stopped


def test_full_run_drives_the_product_loop_without_cards_and_judges_by_code(tmp_path):
    expected = str(probe.make_task_files(tmp_path))
    assert expected == str(14 + 8 + 46 + 60 + 93 * 5)
    model = FakeModel([answer() for _ in range(8)] + task_steps(expected) + task_steps("1"))
    meter = probe.Meter()
    part1, part2 = probe.run_all(model, meter, tmp_path / "run", pause_sec=0)
    assert len(part1) == 8
    a, b = part2
    assert (a["effort"], a["correct"], a["model_calls"], a["cards"]) == ("low", True, 3, 0)
    assert (b["effort"], b["correct"], b["model_calls"], b["cards"]) == ("medium", False, 3, 0)
    assert a["avg_reasoning_tokens"] == 30
    assert [r.reasoning_effort for r in model.requests[8:]] == ["low"] * 3 + ["medium"] * 3
    assert sorted(t["function"]["name"] for t in model.requests[8].tools) == ["files_edit", "files_read"]
    table = probe.render(part1, part2, meter)
    assert table.count("\n| C") == 4 and table.count("\n| S") == 4 and "| A | low | 3 | 30 |" in table


def test_the_plan_is_shown_without_calling_or_reading_the_login(capsys):
    assert probe.main([]) == 0
    out = capsys.readouterr().out
    assert "모델을 부르지 않았습니다" in out and "$0.50" in out
