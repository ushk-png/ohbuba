"""점검 A 낮음(커널·장부 묶음, 5절 14·15·17). 가짜 모델·임시 OHBUBA_HOME(conftest)만 쓴다."""

from __future__ import annotations

from fakes import FakeClock, ScriptedApprover, make_rig
from ohbuba.commands import handle_command
from ohbuba.models.base import ModelResponse, Usage
from ohbuba.models.fake import text_response, tool_response
from ohbuba.models.recovery import QUOTA, SERVER, ProviderError

RECEIPT = "이번 작업에서 실제로 한 일:"


def err(kind):
    return ProviderError("오류", "이유", "다음", kind=kind)


def raiser(exc):
    def step(request):
        raise exc
    return step


def _new_file(path: str) -> tuple[str, dict]:
    return ("files_edit", {"path": path, "start_line": 1, "end_line": 0, "old_text": "", "new_text": "x"})


# ------------------------------------------------------------------ 14 출력 토큰을 모르는 호출
def test_call_without_output_tokens_is_counted_as_uncounted(tmp_path):
    partial = ModelResponse(text="답", usage=Usage(input_tokens=1000, output_tokens=None, cached_tokens=0),
                            finish_reason="stop")
    rig = make_rig(tmp_path, [partial], clock=FakeClock())
    rig.kernel.handle("안녕")
    row = rig.observer.rows("calls")[-1]
    assert row["output_tokens"] is None and row["cost_usd"] > 0  # 아는 입력분은 합계에 남는다(하한)
    assert row["usage_known"] == 0  # 출력분이 빠졌으니 알려진 것처럼 두지 않는다
    assert rig.observer.unknown_usage_since(0) == 1
    assert "미집계 1회" in rig.sink.responses[-1].status


def test_call_with_full_usage_stays_known(tmp_path):
    rig = make_rig(tmp_path, [text_response("답")], clock=FakeClock())
    rig.kernel.handle("안녕")
    assert rig.observer.rows("calls")[-1]["usage_known"] == 1
    assert "미집계" not in rig.sink.responses[-1].status


# ------------------------------------------------------------------ 15 실행 밖 호출(/검토)의 실패한 시도
def test_failed_attempts_during_review_are_recorded(tmp_path):
    rig = make_rig(tmp_path, [text_response("끝"), raiser(err(SERVER)), raiser(err(SERVER)),
                              text_response("판정: PASS")], clock=FakeClock())
    rig.kernel.handle("요약해 줘")
    rig.kernel.review()
    review_id = rig.kernel.last_run_id
    failed = [r for r in rig.observer.rows("calls") if r["purpose"] == "failed"]
    assert len(failed) == 2 and all(r["run_id"] == review_id for r in failed)
    assert rig.observer.failed_attempts_since(0) == 2
    assert rig.kernel._runless_call_id is None  # 검토가 끝나면 비운다


def test_failed_attempt_outside_any_call_is_still_skipped(tmp_path):
    rig = make_rig(tmp_path, [text_response("x")], clock=FakeClock())
    before = len(rig.observer.rows("calls"))
    rig.kernel._record_failed(None, err(SERVER), 1)  # 실행도 검토도 없으면 붙일 기록이 없다
    assert len(rig.observer.rows("calls")) == before


# ------------------------------------------------------------------ 17 /재개로 이은 작업의 영수증
def test_receipt_after_resume_counts_the_whole_task(tmp_path):
    state = {"n": 0}

    def quota_once(request):
        state["n"] += 1
        if state["n"] == 1:
            raise err(QUOTA)
        return tool_response(_new_file("two.txt"))

    rig = make_rig(tmp_path, [tool_response(_new_file("one.txt")), quota_once, quota_once,
                              text_response("두 파일을 만들었습니다.")],
                   approver=ScriptedApprover(True), clock=FakeClock())
    rig.kernel.handle("파일 두 개 만들어 줘")
    assert rig.sink.responses[-1].outcome == "paused"
    assert handle_command("/재개", rig.kernel, rig.observer) == ""
    answer = rig.sink.responses[-1]
    assert answer.outcome == "answer"
    lines = [line for line in answer.text.splitlines() if line.startswith(RECEIPT)]
    assert len(lines) == 1 and "파일 수정 2회(성공 2" in lines[0]


def test_receipt_after_resume_shows_work_done_before_the_pause(tmp_path):
    state = {"n": 0}

    def quota_once(request):
        state["n"] += 1
        if state["n"] == 1:
            raise err(QUOTA)
        return text_response("만들었습니다.")

    rig = make_rig(tmp_path, [tool_response(_new_file("one.txt")), quota_once, quota_once],
                   approver=ScriptedApprover(True), clock=FakeClock())
    rig.kernel.handle("파일 하나 만들어 줘")
    assert handle_command("/재개", rig.kernel, rig.observer) == ""
    lines = [line for line in rig.sink.responses[-1].text.splitlines() if line.startswith(RECEIPT)]
    assert len(lines) == 1 and "파일 수정 1회(성공 1" in lines[0]  # 이어 간 뒤 도구를 안 써도 앞의 일을 보인다


def test_new_task_starts_a_fresh_receipt(tmp_path):
    rig = make_rig(tmp_path, [tool_response(_new_file("one.txt")), text_response("만들었습니다."),
                              text_response("안녕하세요.")],
                   approver=ScriptedApprover(True), clock=FakeClock())
    rig.kernel.handle("파일 하나 만들어 줘")
    rig.kernel.handle("인사해 줘")
    assert RECEIPT not in rig.sink.responses[-1].text  # 새 요청은 앞 요청의 영수증을 잇지 않는다
