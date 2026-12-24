"""2F-54 PR 8a-1: 커널이 호출한 스레드의 대화 컨텍스트를 고른다(`Kernel.use_context`). 상한은 계속 1이고,
묶지 않은 스레드는 이전과 똑같이 활성 컨텍스트를 쓴다. 가짜 공급자만 쓰고 임시 HOME을 쓴다."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from fakes import make_rig
from ohbuba.errors import ModelError
from ohbuba.kernel.context import ConversationContext
from ohbuba.models.base import ModelRequest
from ohbuba.models.fake import text_response


class _Run:
    """`_RunState`에서 이 시험이 쓰는 것만: 실행 번호와 알림 모으기."""

    def __init__(self, run_id: int) -> None:
        self.run_id = run_id
        self.warnings: list[str] = []

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)


def _kernel(tmp_path):
    return make_rig(tmp_path, [text_response("x")]).kernel


def _other(session_id: str, run_id: int | None = None) -> ConversationContext:
    return ConversationContext(session=SimpleNamespace(session_id=session_id, conversation_id=session_id),
                               run=None if run_id is None else _Run(run_id))


def _in_thread(fn):
    out: dict[str, object] = {}

    def work() -> None:
        try:
            out["value"] = fn()
        except Exception as exc:  # noqa: BLE001
            out["error"] = exc

    t = threading.Thread(target=work)
    t.start()
    t.join(10)
    assert not t.is_alive()
    assert "error" not in out, out.get("error")
    return out["value"]


def test_unbound_threads_use_the_active_context_and_a_bound_thread_uses_its_own(tmp_path):
    k = _kernel(tmp_path)
    active = k._active_context()
    other = _other("S2")
    assert _in_thread(lambda: k._active_context() is active)  # 묶지 않은 스레드는 이전과 같다
    with k.use_context(other):
        assert k._active_context() is other and k._session.session_id == "S2"
        assert _in_thread(lambda: k._active_context() is active)  # 다른 스레드는 영향이 없다
        with k.use_context(active):  # 겹쳐 써도 바깥 것으로 돌아온다
            assert k._active_context() is active
        assert k._active_context() is other
    assert k._active_context() is active


def test_binding_is_released_even_when_the_work_raises(tmp_path):
    k = _kernel(tmp_path)
    active = k._active_context()
    with pytest.raises(RuntimeError):
        with k.use_context(_other("S2")):
            raise RuntimeError("작업 실패")
    assert k._active_context() is active


def test_captured_screens_stay_with_the_conversation_that_took_them(tmp_path):
    k = _kernel(tmp_path)
    a, b = ConversationContext(session=None), ConversationContext(session=None)
    meet = threading.Barrier(2)

    def work(ctx, name):
        def run():
            with k.use_context(ctx):
                k._pending_captures.append({"path": f"{name}.png"})
                meet.wait(2)  # 두 대화가 같은 순간에 화면을 쥐고 있다
                shots, k._pending_captures = k._pending_captures, []  # 다음 메시지에 붙이는 방식 그대로
                return [s["path"] for s in shots]
        return run

    results: dict[str, object] = {}
    threads = [threading.Thread(target=lambda n=n, c=c: results.__setitem__(n, work(c, n)())) for n, c in (("a", a), ("b", b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert results == {"a": ["a.png"], "b": ["b.png"]}  # 다른 대화의 화면이 붙지 않는다


def test_failed_attempt_records_and_notices_go_to_the_calling_conversation(tmp_path):
    k = _kernel(tmp_path)
    recorded: list[dict] = []
    k._observer.record_call = lambda **kw: recorded.append(kw)  # 실패한 시도를 어느 실행·세션에 남기는지만 본다
    k._active_context().runless_call_id = 5  # 활성 대화(A): 실행 밖 호출 기록 번호
    active_session = k._session.session_id
    other = _other("S2", run_id=22)  # 다른 대화(B)의 스레드
    req = ModelRequest(messages=[], tools=[], conv_id="B", model="m")
    err = ModelError("실패", "이유", "다음")
    err.kind = "rate"  # 비용이 안 드는 종류: 기록만 남는다

    _in_thread(lambda: _bound_call(k, other, req, err))
    k._record_failed(req, err, 1)  # 묶지 않은 스레드는 활성 대화(A)로 남긴다
    assert [(r["run_id"], r["session_id"]) for r in recorded] == [(22, "S2"), (5, active_session)]
    assert other.run.warnings == ["기다리는 중"]  # 알림은 B의 실행에만 붙는다
    assert k._active_context().run is None


def _bound_call(k, ctx, req, err):
    with k.use_context(ctx):
        k._record_failed(req, err, 1)
        k._notice("기다리는 중")


def test_runless_call_id_is_per_conversation(tmp_path):
    k = _kernel(tmp_path)
    a, b = k._active_context(), _other("S2")
    a.runless_call_id = 7
    with k.use_context(b):
        assert k._runless_call_id is None
        k._runless_call_id = 9
    assert k._runless_call_id == 7 and b.runless_call_id == 9


def test_late_plan_check_notes_of_two_conversations_do_not_overwrite_each_other(tmp_path):
    k = _kernel(tmp_path)
    check = k._plan_check
    a = k._session.conversation_id
    check._late[a] = "A의 지적"
    check._late["other-conv"] = "다른 대화의 지적"  # 칸이 하나였을 때는 뒤의 것이 앞의 것을 덮었다
    check.start_run()
    assert [m["content"] for m in k._session.conversation if "지적" in str(m.get("content"))] == ["A의 지적"]
    assert check._late == {"other-conv": "다른 대화의 지적"}  # 다른 대화 것은 그 대화가 다음 실행을 시작할 때까지 남는다
