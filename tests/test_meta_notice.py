"""하네스 묶음 1-1a: 판정 함수(맞는 예시와 틀린 예시)와 고정 문구 알림.

가짜 모델, 가짜 시계, 임시 HOME(conftest), 임시 작업 폴더. 실제 모델 호출·네트워크 없음.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from fakes import FakeClock, ScriptedApprover, make_rig
from ohbuba.config import DEFAULTS, Config
from ohbuba.context import Plan
from ohbuba.kernel import meta_notice
from ohbuba.kernel import stall_notice as sn
from ohbuba.kernel.compact import SUMMARY_HEAD
from ohbuba.kernel.loop import CODE_NOTE_HEADS
from ohbuba.kernel.work_contract import NOTICE_HEAD, Requirement
from ohbuba.models.base import Usage
from ohbuba.models.fake import text_response, tool_response
from ohbuba.models.xai import parse_usage
from ohbuba.observe import Observer
from ohbuba.safety.scope import is_protected_key
from ohbuba.supervisor import meta_rules as rules


def step(call, key="a", result="r", ok=True, error=None, **kw) -> rules.Step:
    return rules.Step(call=call, tool="files_read", args_key=key, result_key=result, ok=ok, error_key=error, **kw)


# ---------------------------------------------------------------- 판정 함수
def test_short_run_is_under_fifteen_calls():
    assert rules.is_short_run(14)
    assert not rules.is_short_run(15)


def test_research_run_needs_eight_reads_and_no_change():
    reads = [rules.classify_step("files_read", "read")] * 7
    assert rules.is_research_run(reads, searches=1)  # 공급자 내장 검색도 센다
    assert not rules.is_research_run(reads)
    assert rules.is_research_run([*reads, rules.classify_step("shell_run", "workspace_write", True)])
    for name in ("plan_set", "ledger_record", "memory_save"):
        assert rules.classify_step(name, "workspace_write") is None
    assert not rules.is_research_run([*reads, rules.classify_step("files_edit", "workspace_write")], searches=5)
    assert not rules.is_research_run([*reads, rules.classify_step("shell_run", "workspace_write", False)], searches=5)


def test_progress_stalled_needs_a_list_with_nothing_done_past_half_time():
    assert rules.progress_stalled(900, 1800, items=2, done=0)
    assert not rules.progress_stalled(899, 1800, items=2, done=0)
    assert not rules.progress_stalled(1700, 1800, items=0, done=0)  # 목록 없는 실행
    assert not rules.progress_stalled(1700, 1800, items=2, done=1)  # 계획만 있고 완료가 있는 실행
    assert not rules.progress_stalled(1700, None, items=2, done=0)


def test_same_call_needs_same_arguments_and_same_result():
    assert rules.same_call([step(1), step(2), step(3)]) == ("files_read", 3)
    # 수정 뒤 같은 시험 재실행: 결과가 다르면 알림이 아니다
    assert rules.same_call([step(1, result="1 failed"), step(2, result="2 passed"), step(3, result="3 passed")]) is None
    assert rules.same_call([step(1), step(2)]) is None


def test_same_error_uses_the_threshold():
    errors = [step(i, key=str(i), ok=False, error="boom") for i in (1, 2, 3)]
    assert rules.same_error(errors, 3) == ("files_read", 3)
    assert rules.same_error(errors[:2], 3) is None
    assert rules.same_error([step(1, ok=False, error="x"), step(2, ok=False, error="y")] * 1, 2) is None


def test_compaction_compares_five_calls_each_side():
    before = [step(i, key=str(i)) for i in range(1, 6)]
    after = [step(i, key="z") for i in range(6, 11)]
    result = rules.compare_compaction(before + after, compact_call=5, calls=10)
    assert result is not None and rules.worse(*result) == [rules.SAME_CALL]
    assert rules.worse(*rules.compare_compaction(after + before, compact_call=5, calls=10)) == [rules.SAME_CALL]
    calm = rules.compare_compaction(before + [step(i, key=str(i)) for i in range(6, 11)], compact_call=5, calls=10)
    assert calm is not None and rules.worse(*calm) == []
    assert rules.compare_compaction(before + after, compact_call=4, calls=10) is None  # 직전 호출이 5개 미만
    assert rules.compare_compaction(before + after, compact_call=5, calls=9) is None  # 직후가 아직 5개 미만


def test_failure_tags_allow_several_and_none():
    assert rules.failure_tags({rules.SAME_CALL, rules.NO_PROGRESS}) == ["같은 호출 반복", "비용 대비 진척 부진"]
    assert rules.failure_tags({rules.COMPACTION}) == ["없음"]


def test_reaction_judgment():
    assert rules.reaction(calls=19, sent_call=15, signal_again=False) == "반응함"
    assert rules.reaction(calls=18, sent_call=15, signal_again=False) is None
    assert rules.reaction(calls=16, sent_call=15, signal_again=True) == "무반응"
    old = [step(i) for i in (1, 2, 3)]
    assert not rules.recurred(rules.SAME_CALL, old, sent_call=15, error_threshold=3)  # 창에 남은 것만으로는 아니다
    assert not rules.recurred(rules.SAME_CALL, old + [step(15, key="b")], sent_call=15, error_threshold=3)
    assert rules.recurred(rules.SAME_CALL, old + [step(16)], sent_call=15, error_threshold=3)
    assert not rules.recurred(rules.SAME_CALL, old + [step(20)], sent_call=15, error_threshold=3)  # 5호출 밖
    assert rules.state_reaction(calls=16, sent_call=15, resolved=True) == "반응함"
    assert rules.state_reaction(calls=19, sent_call=15, resolved=False) == "무반응"
    assert rules.state_reaction(calls=18, sent_call=15, resolved=False) is None
    before = {rules.SAME_CALL: 0, rules.SAME_ERROR: 0, "blocked": 0}
    calm = [step(i, key=str(i)) for i in range(15, 20)]
    assert rules.compaction_reaction(calm, 19, 15, before, [rules.SAME_CALL]) == "반응함"
    repeated = [step(i) for i in range(15, 20)]
    assert rules.compaction_reaction(repeated, 19, 15, before, [rules.SAME_CALL]) == "무반응"
    assert rules.compaction_reaction(repeated, 18, 15, before, [rules.SAME_CALL]) is None


def test_tests_after_edit_counts_only_test_runs_after_a_change():
    steps = [step(1, test_run=True), step(2, wrote=True), step(3, test_run=True), step(4, test_run=True)]
    assert rules.tests_after_edit(steps) == 2
    assert rules.tests_after_edit(steps[:1]) == 0


def test_input_band():
    assert rules.input_band(None) is None
    assert rules.input_band(199_999) == "100k-200k"
    assert rules.input_band(200_000) == ">=200k"


# ---------------------------------------------------------------- 기록(A)
def test_reasoning_tokens_are_read_only_when_reported():
    assert parse_usage({"output_tokens_details": {"reasoning_tokens": 7}}).reasoning_tokens == 7
    assert parse_usage({"output_tokens": 3}).reasoning_tokens is None


def _record(observer: Observer, usage: Usage, cost: float = 1.0, run_id: int = 1) -> None:
    observer.record_call(run_id=run_id, session_id="s", conv_id="c", purpose="chat", model="m", started_at=1.0,
                         latency_sec=0.1, usage=usage, tool_calls=0, slow=False, cost_usd=cost)


def test_old_database_without_new_columns_still_records(tmp_path):
    path = tmp_path / "state.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE calls (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, session_id TEXT,"
               " conv_id TEXT, purpose TEXT, model TEXT, started_at REAL, latency_sec REAL, input_tokens INTEGER,"
               " output_tokens INTEGER, cached_tokens INTEGER, tool_calls INTEGER NOT NULL DEFAULT 0,"
               " slow INTEGER NOT NULL DEFAULT 0)")
    db.commit()
    db.close()
    observer = Observer(path)
    _record(observer, Usage(300_000, 10, 0, None, 5), cost=3.0)
    _record(observer, Usage(1_000, 10, 0, None, 2), cost=1.0)
    rows = observer.rows("calls")
    assert [(r["reasoning_tokens"], r["input_band"]) for r in rows] == [(5, ">=200k"), (2, "<50k")]
    assert observer.run_reasoning_tokens(1) == 7
    assert observer.run_long_input_cost_share(1) == 0.75
    _record(observer, Usage(1_000, 10, 0))
    assert observer.run_reasoning_tokens(1) is None  # 값을 안 준 호출이 있으면 알 수 없음


# ---------------------------------------------------------------- 알림(B)
class Screen(ScriptedApprover):
    def __init__(self) -> None:
        super().__init__(True)
        self.progress: list[str] = []

    def progress_event(self, kind: str, text: str) -> None:
        if kind == sn.NOTICE_KIND:
            self.progress.append(text)


def _events(rig, kind: str) -> list[dict]:
    return [json.loads(r["detail"]) for r in rig.observer.rows("events", kind=kind)]


def _summary(rig) -> dict:
    return json.loads(rig.observer.rows("runs")[0]["summary"])


def _notes(messages) -> list[str]:
    return [str(m["content"]) for m in messages
            if m.get("role") == "user" and str(m.get("content", "")).startswith(NOTICE_HEAD)]


def _same(count: int, tail: str = "끝"):
    return [tool_response(("files_search", {"pattern": "x"})) for _ in range(count)] + [text_response(tail)]


def test_notice_is_held_until_the_fifteenth_call_and_sent_once(tmp_path):
    screen = Screen()
    rig = make_rig(tmp_path, _same(22), approver=screen)
    rig.kernel.handle("목록을 봐줘")
    with_note = [i for i, r in enumerate(rig.model.requests) if any("같은 호출 반복" in n for n in _notes(r.messages))]
    assert with_note[0] == 14  # 15번째 요청부터
    notes = _notes(rig.session.conversation)
    assert len(notes) == 1 and "14번" in notes[0] and notes[0].endswith(meta_notice.HINT)
    assert screen.progress == ["같은 호출이 같은 결과로 14번 반복되고 있어요. 작업은 계속해요."]
    # 도구 호출과 그 결과 사이에 끼지 않는다
    conversation = rig.session.conversation
    for index, message in enumerate(conversation):
        for offset, call in enumerate(message.get("tool_calls") or [], 1):
            assert conversation[index + offset]["tool_call_id"] == call["id"]
    assert notes[0].startswith(CODE_NOTE_HEADS)  # 압축이 사용자 메시지로 세지 않는다
    assert notes[0] not in rig.session.user_texts  # 요청 판정에도 쓰지 않는다
    assert _events(rig, "meta_reaction") == [{"kind": "same_call", "result": "무반응"}]
    assert rig.observer.notice_tally() == {"same_call": {"발동": 1, "무반응": 1}}
    summary = _summary(rig)
    assert summary["tags"] == ["같은 호출 반복"] and not summary["short"] and "tests_after_edit" not in summary


def test_short_run_records_the_signal_without_telling_anyone(tmp_path):
    screen = Screen()
    rig = make_rig(tmp_path, _same(4), approver=screen)
    rig.kernel.handle("목록을 봐줘")
    assert not _notes(rig.session.conversation) and not screen.progress
    assert [e["kind"] for e in _events(rig, "meta_signal")] == ["same_call"]
    assert _summary(rig)["tags"] == ["같은 호출 반복"]


def test_reaction_is_unknown_when_the_run_ends_early_and_reacted_when_it_stops(tmp_path):
    rig = make_rig(tmp_path, _same(14), approver=Screen())  # 알림을 처음 본 호출이 마지막 답
    rig.kernel.handle("목록을 봐줘")
    assert _events(rig, "meta_reaction") == [{"kind": "same_call", "result": "확인 불가"}]
    other = [tool_response(("files_search", {"pattern": str(i)})) for i in range(6)]
    rig = make_rig(tmp_path, _same(14)[:-1] + other + [text_response("끝")], approver=Screen(),
                   workspace_root=tmp_path / "ws2")
    rig.kernel.handle("목록을 봐줘")
    assert _events(rig, "meta_reaction")[-1] == {"kind": "same_call", "result": "반응함"}


def test_disabled_notice_is_not_sent_and_the_model_cannot_change_it(tmp_path):
    screen = Screen()
    config = Config()
    config.raw["supervisor"]["meta"]["notice"]["same_call"] = False
    rig = make_rig(tmp_path, _same(20), approver=screen, config=config)
    rig.kernel.handle("목록을 봐줘")
    assert not _notes(rig.session.conversation) and not screen.progress
    assert _events(rig, "meta_signal")
    for kind in rules.KINDS:
        assert DEFAULTS["supervisor"]["meta"]["notice"][kind] is True
        assert is_protected_key(f"supervisor.meta.notice.{kind}")


@pytest.mark.parametrize("done, expected", [(0, True), (1, False)])
def test_no_progress_tells_only_the_model_with_open_requirement_numbers(tmp_path, done, expected):
    clock, screen = FakeClock(), Screen()

    def slow(index):
        def answer(request):
            clock.advance(70)
            if index == 3 and done:
                rig.session.requirements = (Requirement(1, "가", "done"), Requirement(2, "나"))
            return tool_response(("files_search", {"pattern": str(index)}))
        return answer

    rig = make_rig(tmp_path, [slow(i) for i in range(16)] + [text_response("끝")], clock=clock, approver=screen)
    rig.session.requirements = (Requirement(1, "가"), Requirement(2, "나"))
    rig.session.requirements_user_turns = 0
    rig.kernel.handle("계속해")
    notes = [n for n in _notes(rig.session.conversation) if "진척 부진" in n]
    assert bool(notes) is expected
    if expected:
        assert "남은 요구사항: 1, 2번." in notes[0] and meta_notice.HINT not in notes[0]
    assert not screen.progress  # 진척 부진은 화면에 보이지 않는다


def test_plan_stall_notice(tmp_path):
    screen = Screen()
    steps = [tool_response(("files_search", {"pattern": str(i)})) for i in range(16)] + [text_response("끝")]
    rig = make_rig(tmp_path, steps, approver=screen)
    rig.session.plan = Plan("목표", ("하나", "둘"), 0)
    rig.kernel.handle("계속해")
    notes = _notes(rig.session.conversation)
    assert len(notes) == 1 and "계획 항목 정체" in notes[0]
    assert screen.progress == ["계획 항목이 모델 호출 13번 동안 그대로예요. 작업은 계속해요."]
    assert _summary(rig)["tests_after_edit"] == 0


def test_compaction_that_brings_back_repeats_is_recorded_and_noticed(tmp_path):
    screen = Screen()
    before = [tool_response(("files_search", {"pattern": str(i)})) for i in range(9)]
    big = tool_response(("files_search", {"pattern": "9"}), input_tokens=150_000)
    after = [tool_response(("files_search", {"pattern": "z"})) for _ in range(6)]
    rig = make_rig(tmp_path, before + [big, text_response("요약")] + after + [text_response("끝")], approver=screen)
    rig.kernel.handle("계속해")
    assert any(str(m.get("content", "")).startswith(SUMMARY_HEAD) for m in rig.session.conversation)
    record = _events(rig, "meta_compaction")[0]
    assert record["compared"] and record["suspect"] and record["input_before"] == 150_000 and record["input_after"] == 100
    assert any("압축 품질 의심" in n and "같은 호출 0→4" in n for n in _notes(rig.session.conversation))
    assert any("압축 품질 의심" in t for t in screen.progress)
