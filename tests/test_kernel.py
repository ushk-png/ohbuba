from __future__ import annotations

import copy

import pytest

from fakes import make_rig
from ohbuba.config import DEFAULTS, Config
from ohbuba.errors import ModelError
from ohbuba.models.fake import text_response, tool_response


@pytest.fixture
def rig_factory(tmp_path):
    rigs = []

    def factory(steps, **kw):
        rig = make_rig(tmp_path, steps, **kw)
        rigs.append(rig)
        return rig

    yield factory
    for rig in rigs:
        rig.audit.close()
        rig.ledger.close()
        rig.observer.close()


def _config(**overrides):
    raw = copy.deepcopy(DEFAULTS)
    raw.update(overrides)
    return Config(raw)


def test_direct_answer_goes_through_exit_once(rig_factory):
    rig = rig_factory([text_response("안녕하세요")])
    rig.kernel.handle("안녕")
    assert [r.text for r in rig.sink.responses] == ["안녕하세요"]
    assert rig.sink.responses[0].outcome == "answer"
    assert rig.observer.rows("runs")[0]["status"] == "answered"


def test_tool_turn_reads_file_and_answers(rig_factory):
    rig = rig_factory(
        [tool_response(("files_read", {"path": "a.txt"})), text_response("두 줄입니다")]
    )
    (rig.workspace_root / "a.txt").write_text("하나\n둘\n", encoding="utf-8")
    rig.kernel.handle("그 파일 요약해 줘")
    roles = [m["role"] for m in rig.session.conversation]
    assert roles == ["user", "assistant", "tool", "assistant"]
    assert "1\t하나" in rig.session.conversation[2]["content"]
    assert rig.session.conversation[2]["tool_call_id"] == "call_0"
    assert len(rig.sink.responses) == 1
    # 2F-4 D1: 도구를 쓴 요청에는 코드가 만든 영수증 한 줄이 답 아래에 붙는다(읽기만 했으면 "파일 변경 없음")
    assert rig.sink.responses[0].text == "두 줄입니다\n\n이번 작업에서 실제로 한 일: 파일 변경 없음"


def _raises(exc):
    def step(_req):
        raise exc

    return step


@pytest.mark.parametrize(
    "steps",
    [
        [text_response("ok")],
        [tool_response(("files_read", {"path": "없음.txt"})), text_response("없네요")],
        [tool_response(("nope", {}))] + [text_response("x")],
        [_raises(ModelError("w", "y", "n"))],
        [_raises(RuntimeError("boom"))],
        [text_response("")],
    ],
)
def test_every_path_delivers_exactly_one_response(rig_factory, steps):
    rig = rig_factory(steps)
    rig.kernel.handle("x")
    assert len(rig.sink.responses) == 1


def test_model_error_is_delivered_with_what_why_next(rig_factory):
    def boom(_req):
        raise ModelError("연결 실패", "서버 무응답", "잠시 뒤 다시 시도")

    rig = rig_factory([boom])
    rig.kernel.handle("x")
    resp = rig.sink.responses[0]
    assert resp.outcome == "error"
    assert "오류: 연결 실패" in resp.text and "이유:" in resp.text and "다음:" in resp.text
    assert rig.observer.rows("runs")[0]["status"] == "model_error"


def test_internal_error_still_goes_through_exit(rig_factory):
    def bug(_req):
        raise RuntimeError("boom")

    rig = rig_factory([bug])
    rig.kernel.handle("x")
    assert rig.sink.responses[0].outcome == "error"
    assert "RuntimeError" in rig.sink.responses[0].text
    assert rig.observer.rows("runs")[0]["status"] == "internal_error"


def test_message_list_only_appends_between_calls(rig_factory):
    """N번째 호출의 메시지 목록(꼬리 제외)은 N+1번째 호출의 앞부분과 같다."""
    rig = rig_factory(
        [
            tool_response(("files_read", {"path": "a.txt"})),
            tool_response(("files_read", {"path": "a.txt", "start_line": 1, "end_line": 1})),
            text_response("끝"),
            text_response("두 번째 턴"),
        ]
    )
    (rig.workspace_root / "a.txt").write_text("x\ny\n", encoding="utf-8")
    rig.kernel.handle("읽어")
    rig.kernel.handle("다시")  # 턴 경계를 넘어서도 성립해야 한다
    reqs = rig.model.requests
    assert len(reqs) == 4
    for earlier, later in zip(reqs, reqs[1:], strict=False):
        body = earlier.messages[:-1]  # 꼬리 제외
        assert later.messages[: len(body)] == body
    assert reqs[0].tools == reqs[1].tools == reqs[2].tools


def test_tail_is_last_only_and_never_stored(rig_factory):
    rig = rig_factory([tool_response(("files_read", {"path": "a.txt"})), text_response("끝")])
    (rig.workspace_root / "a.txt").write_text("x\n", encoding="utf-8")
    rig.kernel.handle("읽어")
    for req in rig.model.requests:
        tails = [m for m in req.messages if "[시스템 상태" in str(m["content"])]
        assert len(tails) == 1 and req.messages[-1] is not None
        assert "[시스템 상태" in req.messages[-1]["content"]
        assert "현재 프로필: coder" in req.messages[-1]["content"]
    assert all("[시스템 상태" not in str(m["content"]) for m in rig.session.conversation)


def test_one_conv_id_per_session(rig_factory):
    rig = rig_factory([text_response("a"), text_response("b")])
    rig.kernel.handle("1")
    rig.kernel.handle("2")
    ids = {r.conv_id for r in rig.model.requests}
    assert ids == {rig.session.conv_id}
    assert {c["conv_id"] for c in rig.observer.rows("calls")} == {rig.session.conv_id}


def test_parallel_tool_calls_run_in_order(rig_factory):
    rig = rig_factory(
        [
            tool_response(
                ("files_read", {"path": "a.txt"}), ("files_read", {"path": "b.txt"}),
                ("files_read", {"path": "c.txt"}),
            ),
            text_response("끝"),
        ]
    )
    for name in "abc":
        (rig.workspace_root / f"{name}.txt").write_text(f"내용-{name}\n", encoding="utf-8")
    rig.kernel.handle("셋 다")
    tool_msgs = [m for m in rig.session.conversation if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["call_0", "call_1", "call_2"]
    assert ["내용-a", "내용-b", "내용-c"] == [m["content"].split("\t")[-1] for m in tool_msgs]


def test_bad_tool_calls_become_tool_errors_not_crashes(rig_factory):
    rig = rig_factory(
        [
            tool_response(("files_read", "{깨진 json"), ("nope", {}), ("files_read", {"x": 1})),
            text_response("끝"),
        ]
    )
    rig.kernel.handle("x")
    tool_msgs = [m["content"] for m in rig.session.conversation if m["role"] == "tool"]
    assert len(tool_msgs) == 3
    assert all(m.startswith("오류:") and "이유:" in m and "다음:" in m for m in tool_msgs)
    assert rig.sink.responses[0].outcome == "answer"


def test_reasoning_items_are_kept_for_replay(rig_factory):
    from ohbuba.models.base import ModelResponse, Usage

    item = {"type": "reasoning", "id": "r1", "encrypted_content": "opaque"}
    resp = ModelResponse(text="답", usage=Usage(1, 1, 0), reasoning_items=(item,))
    rig = rig_factory([resp])
    rig.kernel.handle("x")
    assert rig.session.conversation[-1]["x_reasoning"] == [item]


def test_completion_check_gates_the_exit(rig_factory):
    attempts = []

    def check(_session):
        attempts.append(1)
        return "테스트 실패" if len(attempts) == 1 else None

    rig = rig_factory([text_response("끝났어요"), text_response("진짜 끝")], checks=[check])
    rig.kernel.handle("x")
    assert len(attempts) == 2
    assert [r.text for r in rig.sink.responses] == ["진짜 끝"]
    assert any("[완료 검사 실패] 테스트 실패" in str(m["content"]) for m in rig.session.conversation)


def test_empty_check_list_by_default(rig_factory):
    assert rig_factory([text_response("ok")]).kernel.completion_checks == []


# ---- 시간 상한과 느림


@pytest.mark.usefixtures("legacy_limits")
def test_time_limit_stops_run_and_records(rig_factory, clock):
    def slow_tool_turn(_req):
        clock.advance(25 * 60 + 1)
        return tool_response(
            ("files_read", {"path": "a.txt"}), ("files_read", {"path": "a.txt"})
        )

    rig = rig_factory([slow_tool_turn, text_response("도달하면 안 됨")], clock=clock)
    (rig.workspace_root / "a.txt").write_text("x\n", encoding="utf-8")
    rig.kernel.handle("x")
    resp = rig.sink.responses[0]
    assert resp.outcome == "time_limit" and "15" in resp.text
    assert len(rig.model.requests) == 1  # 더 호출하지 않음
    assert rig.observer.rows("runs")[0]["status"] == "time_limit"
    kinds = [e["kind"] for e in rig.observer.rows("events")]
    assert "time_limit" in kinds
    # 안 돌린 도구 호출도 짝이 되는 결과를 남겨 대화가 깨지지 않는다.
    tool_msgs = [m for m in rig.session.conversation if m["role"] == "tool"]
    assert len(tool_msgs) == 2 and all("실행하지 않음" in m["content"] for m in tool_msgs)


def test_time_limit_is_configurable_and_checked_before_each_call(rig_factory, clock):
    def one_minute(_req):
        clock.advance(60)
        return tool_response(("files_read", {"path": "a.txt"}))

    config = _config(run_time_limit_min=2, slow_call_sec=3600)
    config.raw["limits"]["grace"]["level_interactive"] = 0  # 이 시험은 기존 하드 한도(유예 수준 끔, Rev 2.3)를 본다
    rig = rig_factory([one_minute, one_minute, one_minute, text_response("x")], clock=clock, config=config)
    (rig.workspace_root / "a.txt").write_text("x\n", encoding="utf-8")
    rig.kernel.handle("x")
    assert rig.sink.responses[0].outcome == "time_limit"
    assert len(rig.model.requests) == 2


def test_slow_call_is_marked_but_run_continues_and_is_recorded_separately(rig_factory, clock):
    def slow_answer(_req):
        clock.advance(61)
        return text_response("느렸지만 답함")

    rig = rig_factory([slow_answer], clock=clock)
    rig.kernel.handle("x")
    resp = rig.sink.responses[0]
    assert resp.outcome == "answer" and "느린 응답" in resp.status
    assert [e["kind"] for e in rig.observer.rows("events")] == ["slow_call"]
    assert rig.observer.rows("calls")[0]["slow"] == 1


def test_fast_call_is_not_marked_slow(rig_factory, clock):
    rig = rig_factory([text_response("ok")], clock=clock)
    rig.kernel.handle("x")
    assert "느린 응답" not in rig.sink.responses[0].status
    assert rig.observer.rows("events") == []


def test_calls_are_recorded_with_provider_reported_usage_and_purpose(rig_factory):
    rig = rig_factory([text_response("ok", input_tokens=1234, output_tokens=5, cached_tokens=1000)])
    rig.kernel.handle("x")
    call = rig.observer.rows("calls")[0]
    assert (call["input_tokens"], call["output_tokens"], call["cached_tokens"]) == (1234, 5, 1000)
    assert call["purpose"] == "chat"
    assert "1,234" in rig.sink.responses[0].status
