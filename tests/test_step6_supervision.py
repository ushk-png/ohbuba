"""설계서 6단계 (가): 감독관 연결. 가짜 모델, 임시 HOME. 실제 모델 호출·네트워크 없음."""

from __future__ import annotations

import threading

import pytest

from fakes import ScriptedApprover
from ohbuba.models.fake import text_response, tool_response
from ohbuba.supervisor import checkpoint_rules as rules
from ohbuba.supervisor import review_rules
from ohbuba.supervisor.budget import Budget
from test_checkpoint import BIG, _judged, _notes, _read, _research, _rig, _route
from test_kernel_supervisor_hooks import REQUEST


class Screen(ScriptedApprover):
    """notify와 verify_state를 받는 승인 대역(웹 화면 대신)."""

    def __init__(self) -> None:
        super().__init__(True)
        self.lines: list[str] = []
        self.verified: list[tuple[int, str, bool]] = []

    def notify(self, text, channel=None, **_):
        self.lines.append(text)

    def verify_state(self, run_id, line, reinforce, channel):
        self.verified.append((run_id, line, reinforce))


def _screen(rig):
    screen = rig.kernel._approver = Screen()
    return screen


def _slow(gate, text):
    def call(request):
        assert gate.wait(10)
        return text_response(text)

    return call


# ---------------------------------------------------------------- 판정과 비용
def test_budget_keeps_the_completion_share():
    budget = Budget()
    assert budget.reserve(0.11) and not budget.reserve(0.01)  # 검토 몫 $0.04는 남긴다
    assert budget.reserve(0.04, completion=True) and not budget.reserve(0.001, completion=True)
    budget.settle(0.11, 0.01)
    assert budget.reserve(0.05)


def test_budget_does_not_leak_between_threads():
    budget = Budget()
    threads = [threading.Thread(target=lambda: budget.reserve(0.01, completion=True)) for _ in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert budget.spent <= rules.MAX_MODEL_USD + 1e-9


def test_concrete_passes_only_what_code_can_confirm():
    answer = ("빠진 것 | 1 | 자유 문장 | 원문=가격을 비교해 | 파일=a.txt | 도구=files_read | 요구사항=2\n"
              "근거 부족 | 0 | x | 원문=없는 말이다 | 파일=nope | 도구=rm | 요구사항=9 | 확신도=99")
    found = review_rules.concrete(answer, request="두 곳의 가격을 비교해 줘", file_ok=lambda p: p == "a.txt",
                                  tools={"files_read"}, numbers={1, 2})
    assert found == ["원문 “가격을 비교해”", "파일 a.txt", "도구 files_read", "요구사항 2번"]


def test_shortages_are_only_what_code_checked():
    base = dict(last_edit_seq=0, last_test_fail_seq=0, last_test_ok_seq=0, open_numbers=[], done=set(), used=0)
    assert review_rules.shortages(**base) == []
    failed = {**base, "last_edit_seq": 1, "last_test_fail_seq": 2}
    assert review_rules.shortages(**failed)[0][0] == "test"
    assert review_rules.shortages(**{**failed, "last_test_ok_seq": 3}) == []
    assert review_rules.shortages(**{**failed, "done": {"test"}}) == []  # 항목당 1번
    assert review_rules.shortages(**{**base, "open_numbers": [2], "used": 2}) == []  # 실행당 2번


# ---------------------------------------------------------------- 커널 경로
def test_the_user_does_not_wait_for_a_slow_supervisor(tmp_path):
    gate = threading.Event()
    rig = _rig(tmp_path, [*_research("결론 A"), text_response("네")], verify=True)
    _route(rig, _slow(gate, "빠진 것 | 0 | 가격 | 원문=자료를 조사해"))
    screen = _screen(rig)
    rig.kernel.handle("자료를 조사해 줘")
    assert "결론 A" in rig.sink.responses[-1].text and not gate.is_set() and screen.verified == []  # 답이 먼저
    assert "검증 중" in rig.sink.responses[-1].status + rig.sink.responses[-1].text
    gate.set()
    rig.kernel._supervision.wait()
    ((_, line, reinforce),) = screen.verified
    assert line == "추가 확인: 빠진 것 - 가격" and reinforce
    rig.kernel.handle("고마워")
    (note,) = _notes(rig)
    assert "원문 “자료를 조사해”" in note and "가격" not in note  # 감독관이 쓴 문장은 가지 않는다


def test_a_new_conversation_drops_the_pending_review(tmp_path):
    gate = threading.Event()
    rig = _rig(tmp_path, [*_research("결론 A"), text_response("네")], verify=True)
    _route(rig, _slow(gate, "빠진 것 | 0 | x"))
    screen = _screen(rig)
    rig.kernel.handle("자료를 조사해 줘")
    rig.kernel.new_conversation()
    gate.set()
    rig.kernel._supervision.wait()
    assert screen.lines == [] and all(line == "" for _, line, _ in screen.verified)
    rig.kernel.handle("안녕")
    assert _notes(rig) == []


@pytest.mark.parametrize("reply", ["아무 말", RuntimeError("끊김")])
def test_a_failing_supervisor_does_not_break_the_work(tmp_path, reply):
    def judge(request):
        if isinstance(reply, Exception):
            raise reply
        return text_response(reply)

    rig = _rig(tmp_path, [*_research("결론 A"), text_response("네")], verify=True)
    _route(rig, judge)
    screen = _screen(rig)
    rig.kernel.handle("자료를 조사해 줘")
    rig.kernel._supervision.wait()
    assert rig.sink.responses[-1].outcome == "answer" and [v[1:] for v in screen.verified] == [("", False)]
    rig.kernel.handle("고마워")
    assert rig.sink.responses[-1].outcome == "answer" and _notes(rig) == []


def test_open_requirements_are_reinforced_once_without_a_supervisor(tmp_path):
    rig = _rig(tmp_path, [text_response("했습니다")] * 6, verify=True)
    rig.kernel.handle(REQUEST)
    reinforced = [m["content"] for m in rig.session.conversation if "아직 끝나지 않았습니다" in str(m["content"])]
    assert len(reinforced) == 1 and _judged(rig) == []
    assert rig.sink.responses[-1].outcome == "answer"


def test_no_reinforcement_when_the_setting_is_off(tmp_path):
    rig = _rig(tmp_path, [text_response("했습니다")] * 6)
    rig.kernel.handle(REQUEST)
    assert not [m for m in rig.session.conversation if "아직 끝나지 않았습니다" in str(m["content"])]


def test_completion_review_uses_the_done_condition_of_the_intent_record(tmp_path):
    item = {"goal": "a.txt 정리", "done_when": "제목이 있다"}
    steps = [tool_response(("intent_set", {"relation": "새 일", "items": [item]}), input_tokens=BIG),
             *[_read(f"f{i}.txt") for i in range(14)], text_response("정리했습니다", input_tokens=BIG)]
    rig = _rig(tmp_path, steps, verify=True)
    _route(rig, text_response("빠진 것 | 1 | 제목 없음 | 파일=a.txt"))
    screen = _screen(rig)
    rig.kernel.handle("파일을 확인해 줘")
    rig.kernel._supervision.wait()
    (check,) = _judged(rig)
    assert "완료 조건: 제목이 있다" in check.messages[1]["content"]
    ((_, line, _),) = screen.verified
    assert line == "추가 확인: 빠진 것(항목 1번) - 제목 없음"


def test_a_short_task_calls_no_supervisor(tmp_path):
    rig = _rig(tmp_path, [_read(), text_response("끝")], checkpoint=True, verify=True)
    rig.kernel.handle("자료를 조사해 줘")
    rig.kernel._supervision.wait()
    assert _judged(rig) == []


def test_stop_drops_the_review_of_the_stopped_run(tmp_path):
    rig = _rig(tmp_path, _research("결론 A"), verify=True)
    screen = _screen(rig)
    screen.stop_requested = True
    rig.kernel.handle("자료를 조사해 줘")
    rig.kernel._supervision.wait()
    assert _judged(rig) == []
