"""감독 도입 4단계(막힘 알림): 무응답·거부 알림과 진척 신호.

가짜 모델, 가짜 시계, 가짜 타이머, 임시 HOME(conftest), 임시 작업 폴더. 실제 모델 호출·네트워크 없음.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from fakes import FakeClock, ScriptedApprover, make_rig
from ohbuba.context import Plan
from ohbuba.errors import ModelError
from ohbuba.kernel import stall_notice as sn
from ohbuba.models.fake import FakeModel, text_response, tool_response

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

UNRESPONSIVE = "응답이 오래 걸리는 중이에요(3분 넘음). 작업은 아직 진행 중이에요."


class RecordingApprover(ScriptedApprover):
    def __init__(self, answers=True) -> None:
        super().__init__(answers)
        self.progress: list[tuple[str, str]] = []
        self.waited_sec = 0.0
        self.last_outcome = ""

    def progress_event(self, kind: str, text: str) -> None:
        self.progress.append((kind, text))


class FakeScheduler:
    """threading.Timer 대신 쓰는 가짜 타이머. 시험이 직접 울린다."""

    def __init__(self) -> None:
        self.jobs: list[FakeScheduler.Job] = []

    class Job:
        def __init__(self, delay: float, fn) -> None:
            self.delay, self.fn = delay, fn
            self.cancelled = False
            self.fired = False

        def cancel(self) -> None:
            self.cancelled = True

    def __call__(self, delay: float, fn):
        job = self.Job(delay, fn)
        self.jobs.append(job)
        return job

    def fire_due(self, elapsed: float) -> None:
        for job in self.jobs:
            if not job.cancelled and not job.fired and job.delay <= elapsed:
                job.fired = True
                job.fn()

    def fire_even_if_cancelled(self) -> None:
        """해제와 울림이 엇갈린 경우: 취소된 타이머도 늦게 불릴 수 있다."""
        for job in self.jobs:
            if not job.fired:
                job.fired = True
                job.fn()


class TimedModel(FakeModel):
    """호출마다 가짜 시간이 흐르고, 그사이 울릴 타이머를 호출이 끝나기 전에 울린다."""

    def __init__(self, steps, clock: FakeClock, sched: FakeScheduler, seconds: list[float], approver) -> None:
        super().__init__(steps)
        self.clock, self.sched, self.seconds, self.approver = clock, sched, list(seconds), approver
        self.notices_before_return: list[list[str]] = []
        self.raise_on: set[int] = set()

    def complete(self, request):
        index = len(self.requests)
        sec = self.seconds[index] if index < len(self.seconds) else 1.0
        self.clock.advance(sec)
        self.sched.fire_due(sec)
        self.notices_before_return.append([t for k, t in self.approver.progress if t == UNRESPONSIVE])
        if index in self.raise_on:
            self.requests.append(request)
            raise ModelError("모델 오류", "가짜 실패", "다시 시도하세요.")
        return super().complete(request)


@pytest.fixture
def sched(monkeypatch):
    fake = FakeScheduler()
    monkeypatch.setattr(sn, "schedule", fake)
    sn._runs.clear()
    return fake


def _notices(approver) -> list[str]:
    return [t for k, t in approver.progress if k == sn.NOTICE_KIND]


def _signals(rig) -> list[str]:
    return [str(r["detail"]) for r in rig.audit.rows("signal")]


# ---------------------------------------------------------------- 무응답
def test_unresponsive_fires_once_before_the_call_returns(tmp_path, sched):
    clock, approver = FakeClock(), RecordingApprover()
    rig = make_rig(tmp_path, [], clock=clock, approver=approver)
    model = TimedModel([tool_response(("files_list", {"path": "."})), tool_response(("files_list", {"path": "."})),
                       text_response("끝")],
                       clock, sched, [10.0, 181.0, 400.0], approver)
    rig.kernel._model = model
    rig.kernel.handle("안녕")
    assert model.notices_before_return == [[], [UNRESPONSIVE], [UNRESPONSIVE]]  # 180초 전 없음, 긴 호출은 끝나기 전에 1회
    assert _notices(approver) == [UNRESPONSIVE]  # 두 번째 긴 호출에서는 없음
    assert [j.delay for j in sched.jobs] == [180.0, 180.0]  # 이미 알린 실행에서는 다음 호출에 타이머를 걸지 않는다
    assert all(j.cancelled for j in sched.jobs)  # 끝나면 해제


def test_unresponsive_not_before_180(tmp_path, sched):
    clock, approver = FakeClock(), RecordingApprover()
    rig = make_rig(tmp_path, [], clock=clock, approver=approver)
    model = TimedModel([text_response("답")], clock, sched, [179.9], approver)
    rig.kernel._model = model
    rig.kernel.handle("안녕")
    assert sched.jobs[0].delay == 180.0
    assert _notices(approver) == []  # 180초 전에는 알림 없음


def test_timer_cleaned_up_on_error(tmp_path, sched):
    clock, approver = FakeClock(), RecordingApprover()
    rig = make_rig(tmp_path, [], clock=clock, approver=approver)
    model = TimedModel([text_response("답")], clock, sched, [5.0], approver)
    model.raise_on.add(0)
    rig.kernel._model = model
    rig.kernel.handle("안녕")
    assert sched.jobs and all(j.cancelled for j in sched.jobs)
    sched.fire_even_if_cancelled()
    assert _notices(approver) == []


def test_late_timer_after_finish_does_nothing(tmp_path, sched):
    clock, approver = FakeClock(), RecordingApprover()
    rig = make_rig(tmp_path, [], clock=clock, approver=approver)
    model = TimedModel([text_response("답")], clock, sched, [5.0], approver)
    rig.kernel._model = model
    rig.kernel.handle("안녕")
    sched.fire_even_if_cancelled()
    assert _notices(approver) == []


def test_timer_cleaned_up_on_stop(tmp_path, sched):
    clock, approver = FakeClock(), RecordingApprover()
    rig = make_rig(tmp_path, [], clock=clock, approver=approver)

    class StopModel(TimedModel):
        def complete(self, request):
            approver.stop_requested = True
            return super().complete(request)

    model = StopModel([text_response("답")], clock, sched, [200.0], approver)
    rig.kernel._model = model
    rig.kernel.handle("안녕")
    assert model.notices_before_return[0] == [UNRESPONSIVE]  # 중지 요청이 있어도 호출 중이면 알린다
    assert all(j.cancelled for j in sched.jobs)
    sched.fire_even_if_cancelled()
    assert _notices(approver) == [UNRESPONSIVE]


def test_notice_from_timer_thread_is_delivered(tmp_path, sched):
    clock, approver = FakeClock(), RecordingApprover()
    rig = make_rig(tmp_path, [text_response("답")], clock=clock, approver=approver)
    run = type("R", (), {"run_id": 7})()
    with sn.watch_model_call(rig.kernel, run):
        t = threading.Thread(target=sched.jobs[0].fn)
        t.start()
        t.join(5)
        assert _notices(approver) == [UNRESPONSIVE]
    assert sched.jobs[0].cancelled


# ---------------------------------------------------------------- 거부
EDIT = ("files_edit", {"path": "a.txt", "start_line": 1, "end_line": 1, "old_text": "alpha", "new_text": "beta"})


def _edit_ws(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "a.txt").write_text("alpha\n")
    return ws


def _denials(rig):
    return [(r["run_id"], r["tool"], r["detail"]) for r in rig.audit.rows("denial")]


def test_auto_rule_denial_notifies_once_without_reason_or_args(tmp_path, sched):
    approver = RecordingApprover(True)
    rig = make_rig(tmp_path, [
        tool_response(("files_read", {"path": str(__import__("ohbuba.config", fromlist=["ohbuba_home"]).ohbuba_home() / "approvals" / "rules.yaml")})),
        tool_response(("files_read", {"path": str(__import__("ohbuba.config", fromlist=["ohbuba_home"]).ohbuba_home() / "approvals" / "rules.yaml")})),
        text_response("끝"),
    ], approver=approver)
    rig.kernel.handle("설정 읽어줘")
    notes = _notices(approver)
    assert _denials(rig), "자동 규칙 거부가 기록되어야 한다"
    assert notes == ["자동 규칙이 동작 하나를 막았어요(files_read). 작업은 계속해요."]
    assert "rules" not in notes[0] and "~" not in notes[0]


def test_user_rejection_does_not_notify(tmp_path, sched):
    approver = RecordingApprover(False)
    ws = _edit_ws(tmp_path)
    rig = make_rig(tmp_path, [tool_response(EDIT), text_response("끝")], approver=approver, workspace_root=ws)
    rig.kernel.handle("고쳐")
    assert approver.cards and any(str(d[2]).startswith("사용자가 거절함") for d in _denials(rig))
    assert (ws / "a.txt").read_text() == "alpha\n"
    assert _notices(approver) == []


def test_denial_without_run_id_is_ignored(tmp_path, sched):
    approver = RecordingApprover(True)
    rig = make_rig(tmp_path, [text_response("끝")], approver=approver)
    run = type("R", (), {"run_id": 3, "calls": 0, "wait_base": 0.0, "warnings": []})()
    run.warn = run.warnings.append
    sn.begin_run(rig.kernel, run)
    rig.audit.write("denial", tool="web", ok=False, detail="웹 요청 거부")
    rig.kernel._run = run
    sn.after_tool(rig.kernel, run, "web", 0)
    assert run.warnings == []
    assert _notices(approver) == []


def test_approval_timeout_notifies_with_timeout_text(tmp_path, sched):
    approver = RecordingApprover(False)
    approver.last_outcome = "expired"
    ws = _edit_ws(tmp_path)
    rig = make_rig(tmp_path, [tool_response(EDIT), text_response("끝")], approver=approver, workspace_root=ws)
    rig.kernel.handle("고쳐")
    denials = _denials(rig)
    assert approver.cards and any(str(d[2]).startswith("응답 없음") for d in denials)
    assert _notices(approver) == ["승인 시간이 지나 동작 하나를 실행하지 않았어요(files_edit)."]


# ---------------------------------------------------------------- 진척 신호
def _tool_steps(n: int):
    # 호출마다 인자를 다르게 둔다. 같은 호출이 10번 실패하면 실행이 멈추기 때문이다.
    return [tool_response(("files_list", {"path": f"./{i}"})) for i in range(n)] + [text_response("끝")]


def test_progress_stall_recorded_after_12_calls_with_plan(tmp_path, sched):
    rig = make_rig(tmp_path, _tool_steps(13), approver=RecordingApprover())
    rig.session.plan = Plan("목표", ("하나", "둘"), 0)
    rig.kernel.handle("계속")
    stall = [s for s in _signals(rig) if s.startswith("progress_stall:")]
    assert len(stall) == 1
    assert stall[0].split(":")[1].isdigit()


def test_progress_stall_not_recorded_without_plan(tmp_path, sched):
    rig = make_rig(tmp_path, _tool_steps(13), approver=RecordingApprover())
    rig.kernel.handle("계속")
    assert not [s for s in _signals(rig) if s.startswith("progress_stall:")]


def test_progress_stall_resets_when_plan_changes(tmp_path, sched):
    rig = make_rig(tmp_path, _tool_steps(13), approver=RecordingApprover())
    rig.session.plan = Plan("목표", ("하나", "둘"), 0)
    calls = {"n": 0}
    real = rig.kernel._model.complete

    def complete(request):
        calls["n"] += 1
        if calls["n"] == 6:
            rig.session.plan = Plan("목표", ("하나", "둘"), 1)
        return real(request)

    rig.kernel._model.complete = complete
    rig.kernel.handle("계속")
    assert not [s for s in _signals(rig) if s.startswith("progress_stall:")]


def test_approval_wait_over_10_minutes_recorded_once(tmp_path, sched):
    approver = RecordingApprover()
    rig = make_rig(tmp_path, _tool_steps(2), approver=approver)
    approver.waited_sec = 0.0
    real = rig.kernel._model.complete

    def complete(request):
        approver.waited_sec = 601.0  # 실행 도중 승인 대기가 쌓였다
        return real(request)

    rig.kernel._model.complete = complete
    rig.kernel.handle("계속")
    got = [s for s in _signals(rig) if s.startswith("approval_wait:")]
    assert got == ["approval_wait:601"]


def test_approval_wait_at_10_minutes_not_recorded(tmp_path, sched):
    approver = RecordingApprover()
    rig = make_rig(tmp_path, _tool_steps(2), approver=approver)
    real = rig.kernel._model.complete

    def complete(request):
        approver.waited_sec = 600.0  # 실행 도중 쌓인 승인 대기가 꼭 10분
        return real(request)

    rig.kernel._model.complete = complete
    rig.kernel.handle("계속")
    assert not [s for s in _signals(rig) if s.startswith("approval_wait:")]  # 10분 초과일 때만


def test_budget_marks_40_and_90_once_and_limit_near_unchanged(tmp_path, sched):
    clock, approver = FakeClock(), RecordingApprover()
    rig = make_rig(tmp_path, [], clock=clock, approver=approver)
    # 30분 한도: 40% = 720초, 80% = 1440초, 90% = 1620초
    model = TimedModel([tool_response(("files_list", {"path": "."})), tool_response(("files_list", {"path": "."})),
                        tool_response(("files_list", {"path": "."})), text_response("끝")],
                       clock, sched, [100.0, 700.0, 800.0, 100.0], approver)
    rig.kernel._model = model
    rig.kernel.handle("계속")
    sig = _signals(rig)
    assert sig.count("budget_40:40") == 1
    assert sig.count("budget_90:90") == 1
    near = [t for k, t in approver.progress if k == "limit_near"]
    assert len(near) == 1 and "80%" in near[0]


def test_budget_below_40_not_recorded(tmp_path, sched):
    clock, approver = FakeClock(), RecordingApprover()
    rig = make_rig(tmp_path, [], clock=clock, approver=approver)
    model = TimedModel([text_response("끝")], clock, sched, [100.0], approver)
    rig.kernel._model = model
    rig.kernel.handle("계속")
    assert not [s for s in _signals(rig) if s.startswith("budget_")]


def test_signals_contain_only_name_and_number(tmp_path, sched):
    approver = RecordingApprover()
    rig = make_rig(tmp_path, _tool_steps(13), approver=approver)
    rig.session.plan = Plan("목표", ("하나", "둘"), 0)
    approver.waited_sec = 700.0
    rig.kernel.handle("계속")
    import re
    rows = rig.audit.rows("signal")
    assert rows
    for row in rows:
        assert re.fullmatch(r"[a-z_]+:\d+", row["detail"])
        assert row["tool"] == "" and row["args"] == ""


def test_notices_do_not_change_conversation_or_call_count(tmp_path, sched, monkeypatch):
    real = (sn.watch_model_call, sn.after_tool, sn.check_signals)

    def run(enabled: bool):
        approver = RecordingApprover()
        clock = FakeClock()
        sub = tmp_path / ("on" if enabled else "off")
        sub.mkdir()
        rig = make_rig(sub, [], clock=clock, approver=approver)
        model = TimedModel([tool_response(("files_list", {"path": "."})), text_response("끝")],
                           clock, sched, [200.0, 1.0], approver)
        rig.kernel._model = model
        if not enabled:
            monkeypatch.setattr(sn, "watch_model_call", lambda k, r: __import__("contextlib").nullcontext())
            monkeypatch.setattr(sn, "after_tool", lambda *a, **k: None)
            monkeypatch.setattr(sn, "check_signals", lambda *a, **k: None)
        rig.kernel.handle("계속")
        conv = [(m.get("role"), m.get("content")) for m in rig.session.conversation]
        return conv, len(model.requests), rig.sink.responses[-1].text, _notices(approver)

    on = run(True)
    sn.watch_model_call, sn.after_tool, sn.check_signals = real
    off = run(False)
    assert on[0] == off[0]
    assert on[1] == off[1]
    assert on[2] == off[2]
    assert on[3] == [UNRESPONSIVE]
    assert off[3] == []


def test_constants_are_code_constants():
    assert sn.UNRESPONSIVE_SEC == 180.0
    assert sn.STALL_CALLS == 12
    assert sn.APPROVAL_WAIT_SEC == 600.0
    assert sn.BUDGET_MARKS == (40, 90)
    text = Path(sn.__file__).read_text(encoding="utf-8")
    assert "inject_notice" not in text.split('"""', 2)[-1]


def test_progress_stall_boundary_11_and_12_calls(tmp_path, sched):
    for n, expected in ((10, 0), (11, 1)):
        sub = tmp_path / f"n{n}"
        sub.mkdir()
        rig = make_rig(sub, _tool_steps(n), approver=RecordingApprover())
        rig.session.plan = Plan("목표", ("하나", "둘"), 0)
        rig.kernel.handle("계속")
        assert len(rig.model.requests) == n + 1  # 도구 호출 n번 + 마지막 답 1번
        assert len([s for s in _signals(rig) if s.startswith("progress_stall:")]) == expected


def test_denial_notice_is_once_per_run_across_auto_and_timeout(tmp_path, sched):
    approver = RecordingApprover(False)
    approver.last_outcome = "expired"
    ws = _edit_ws(tmp_path)
    from ohbuba.config import ohbuba_home
    rig = make_rig(tmp_path, [
        tool_response(EDIT),
        tool_response(("files_read", {"path": str(ohbuba_home() / "approvals" / "rules.yaml")})),
        text_response("끝"),
    ], approver=approver, workspace_root=ws)
    rig.kernel.handle("고쳐")
    assert len(_denials(rig)) >= 2
    assert _notices(approver) == ["승인 시간이 지나 동작 하나를 실행하지 않았어요(files_edit)."]
    assert not any("막았어요" in str(m.get("content")) or "승인 시간이 지나" in str(m.get("content"))
                   for m in rig.session.conversation)


# ---------------------------------------------------------------- 검토 수정: 답 끝 상태 줄의 "주의"에 남김
def test_unresponsive_notice_stays_in_final_status_after_later_steps(tmp_path, sched):
    clock, approver = FakeClock(), RecordingApprover()
    rig = make_rig(tmp_path, [], clock=clock, approver=approver)
    model = TimedModel([tool_response(("files_list", {"path": "."})), tool_response(("files_list", {"path": "."})),
                        text_response("끝")], clock, sched, [200.0, 1.0, 1.0], approver)
    rig.kernel._model = model
    rig.kernel.handle("계속")
    kinds = [k for k, _ in approver.progress]
    assert kinds.index(sn.NOTICE_KIND) < len(kinds) - 1  # 알림 뒤에 다른 진행 줄이 와서 화면의 진행 줄은 덮인다
    assert approver.progress[-1][1] != UNRESPONSIVE
    status = rig.sink.responses[-1].status
    assert "주의: " in status and status.count(UNRESPONSIVE) == 1
    assert not any(UNRESPONSIVE in str(m.get("content")) for m in rig.session.conversation)


def test_denial_notices_stay_in_final_status_after_later_steps(tmp_path, sched):
    from ohbuba.config import ohbuba_home
    approver = RecordingApprover(True)
    rig = make_rig(tmp_path, [
        tool_response(("files_read", {"path": str(ohbuba_home() / "approvals" / "rules.yaml")})),
        tool_response(("files_list", {"path": "."})),
        text_response("끝"),
    ], approver=approver)
    rig.kernel.handle("읽어줘")
    text = "자동 규칙이 동작 하나를 막았어요(files_read). 작업은 계속해요."
    kinds = [k for k, _ in approver.progress]
    assert sn.NOTICE_KIND in kinds and kinds.index(sn.NOTICE_KIND) < len(kinds) - 1
    status = rig.sink.responses[-1].status
    assert status.count(text) == 1 and "주의: " in status

    approver2 = RecordingApprover(False)
    approver2.last_outcome = "expired"
    sub = tmp_path / "timeout"
    sub.mkdir()
    ws = _edit_ws(sub)
    rig2 = make_rig(sub, [tool_response(EDIT), tool_response(("files_list", {"path": "."})), text_response("끝")],
                    approver=approver2, workspace_root=ws)
    rig2.kernel.handle("고쳐")
    text2 = "승인 시간이 지나 동작 하나를 실행하지 않았어요(files_edit)."
    assert rig2.sink.responses[-1].status.count(text2) == 1


def test_user_rejection_leaves_no_warning_in_final_status(tmp_path, sched):
    approver = RecordingApprover(False)
    ws = _edit_ws(tmp_path)
    rig = make_rig(tmp_path, [tool_response(EDIT), text_response("끝")], approver=approver, workspace_root=ws)
    rig.kernel.handle("고쳐")
    assert "막았어요" not in rig.sink.responses[-1].status
    assert "승인 시간이 지나" not in rig.sink.responses[-1].status


def test_warn_from_timer_thread_lands_on_the_run(tmp_path, sched):
    approver = RecordingApprover()
    rig = make_rig(tmp_path, [text_response("답")], approver=approver)

    class Run:
        run_id = 11

        def __init__(self):
            self.warnings = []

        def warn(self, text):
            if text not in self.warnings:
                self.warnings.append(text)

    run = Run()
    with sn.watch_model_call(rig.kernel, run):
        t = threading.Thread(target=sched.jobs[-1].fn)
        t.start()
        t.join(5)
        assert run.warnings == [UNRESPONSIVE]
    sched.jobs[-1].fn()  # 해제 뒤 늦게 불려도 더하지 않는다
    assert run.warnings == [UNRESPONSIVE]


# ---------------------------------------------------------------- 검토 수정: 감사 표 전체 대신 마지막 id 뒤의 거부 줄만
def test_denial_scan_reads_only_rows_after_last_id(tmp_path, sched, monkeypatch):
    from ohbuba.config import ohbuba_home
    approver = RecordingApprover(True)
    rig = make_rig(tmp_path, [
        tool_response(("files_list", {"path": "."})),
        tool_response(("files_read", {"path": str(ohbuba_home() / "approvals" / "rules.yaml")})),
        tool_response(("files_list", {"path": "."})),
        text_response("끝"),
    ], approver=approver)
    # 이전 실행의 자동 규칙 거부: 이번 실행에서는 보지 않아야 한다
    rig.audit.write("denial", run_id=0, tool="shell_run", ok=False, detail="에이전트가 만든 설정 변경이라 거부함")
    start_id = rig.audit.last_id()
    queried: list[int] = []
    real_after = rig.audit.denials_after

    def spy(last_id):
        queried.append(last_id)
        return real_after(last_id)

    def no_full_scan(*a, **k):
        raise AssertionError("감사 표 전체를 읽었다")

    monkeypatch.setattr(rig.audit, "denials_after", spy)
    monkeypatch.setattr(rig.audit, "rows", no_full_scan)
    rig.kernel.handle("읽어줘")
    assert len(queried) >= 3
    assert queried[0] == start_id  # 실행 시작 때의 마지막 id부터
    assert queried == sorted(queried) and queried[-1] > start_id  # 처리한 줄 뒤로 옮겨 간다
    assert _notices(approver) == ["자동 규칙이 동작 하나를 막았어요(files_read). 작업은 계속해요."]


def test_audit_denials_after_returns_only_later_denials(tmp_path):
    rig = make_rig(tmp_path, [text_response("끝")], approver=RecordingApprover())
    rig.audit.write("denial", run_id=1, tool="a", detail="앞")
    mark = rig.audit.last_id()
    rig.audit.write("call", run_id=1, tool="b", detail="호출")
    rig.audit.write("denial", run_id=1, tool="c", detail="뒤")
    rows = rig.audit.denials_after(mark)
    assert [r["detail"] for r in rows] == ["뒤"]
    assert rig.audit.denials_after(rig.audit.last_id()) == []
