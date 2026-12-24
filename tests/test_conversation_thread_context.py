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


# ---------------------------------------------------------------- 기억 저장(2F-54 PR 8a-1)
def _memory(tmp_path, **kw):
    from ohbuba.memory.manager import MemoryManager, MemorySettings
    from ohbuba.memory.store import MemoryStore

    settings = MemorySettings(require_evidence=False, **kw)
    manager = MemoryManager(MemoryStore(tmp_path, "proj"), settings, "s")
    current = {"conv": "A"}
    manager.conversation_fn = lambda: current["conv"]
    return manager, current


def _save(manager, text):
    return manager.save(text, scope="user", evidence="", observed=False, user_texts=[])


def test_no_save_request_and_change_notices_stay_with_their_conversation(tmp_path):
    from ohbuba.errors import ToolError

    manager, current = _memory(tmp_path)
    manager.note_user_message("이건 저장하지 마, 참고만 해")  # A에서 말했다
    assert manager.blocked
    with pytest.raises(ToolError):
        _save(manager, "A에서는 못 저장")
    current["conv"] = "B"
    assert not manager.blocked  # B는 막히지 않는다(새 대화는 새 세션처럼)
    entry = _save(manager, "B에서 저장")
    current["conv"] = "A"
    assert manager.drain_events() == ()  # A의 알림에 B의 저장 알림이 섞이지 않는다
    current["conv"] = "B"
    notes = manager.drain_events()
    assert len(notes) == 1 and entry.id in notes[0]


def test_startup_notice_is_shown_once_to_whoever_drains_first(tmp_path):
    manager, current = _memory(tmp_path)
    manager.notify_startup("기억 설정: 시작 알림")
    current["conv"] = "B"
    assert manager.drain_events() == ("기억 설정: 시작 알림",)
    current["conv"] = "A"
    assert manager.drain_events() == ()


def test_waiting_for_a_confirm_card_does_not_block_another_conversations_save(tmp_path):
    manager, current = _memory(tmp_path, save_mode="confirm")
    other_done = threading.Event()
    started = threading.Event()

    def confirm(summary):
        if "느린 카드" in summary:
            started.set()
            return other_done.wait(5)  # 이 카드는 다른 대화의 저장이 끝난 뒤에야 답한다
        return True

    manager.confirm = confirm
    result: dict[str, object] = {}
    slow = threading.Thread(target=lambda: result.__setitem__("slow", _save(manager, "느린 카드")))
    slow.start()
    assert started.wait(5)
    fast = threading.Thread(target=lambda: (_save(manager, "빠른 저장"), other_done.set()))
    fast.start()
    fast.join(5)
    slow.join(5)
    assert not fast.is_alive() and not slow.is_alive()  # 카드를 기다리는 동안 잠금을 쥐고 있었다면 서로 기다려 멈춘다
    assert {e.text for e in manager.store.active()} == {"느린 카드", "빠른 저장"}


def test_update_rechecks_that_the_entry_is_still_active_before_writing(tmp_path):
    from ohbuba.errors import ToolError

    manager, _ = _memory(tmp_path)
    entry = _save(manager, "고칠 항목")

    def confirm(summary):  # 카드를 기다리는 사이 다른 대화가 그 항목을 지운다
        manager.store.remove(entry.id)
        return True

    manager.settings.save_mode = "confirm"
    manager.confirm = confirm
    with pytest.raises(ToolError):
        manager.update(entry.id, "새 내용", evidence="", observed=False, user_texts=[])
    assert manager.store.active() == []  # 지워진 항목이 되살아나거나 새 항목이 생기지 않는다


# ---------------------------------------------------------------- 나머지 공유 값(2F-54 PR 8a-2, 순수 이동)
_PER_CONVERSATION = {
    "last_run_id": 7, "last_run_status": "done", "last_stop": {"kind": "x"}, "_last_run_warnings": ("경고",),
    "_passed_checks": ["검사"], "_model_note": "참고", "_last_patch_hash": "h", "_exec_sec": 1.5, "_batch_wait": 2.5,
    "_deferred": ["/명령"], "_plan_token_mark": 9, "_cloned_dirs": ["d"], "_memory_block": "기억", "_skill_notes": ["스킬"],
    "_tools": object(), "_tool_defs": [{"a": 1}], "_hidden_tools": frozenset({"t"}),
}


def test_values_left_after_a_run_belong_to_their_own_conversation(tmp_path):
    k = _kernel(tmp_path)
    a, b = k._active_context(), _other("S2")
    for name, value in _PER_CONVERSATION.items():
        setattr(k, name, value)  # 활성 대화(A)에 쓴다
    with k.use_context(b):
        for name, value in _PER_CONVERSATION.items():
            assert getattr(k, name) != value, name  # B에는 A의 값이 없다
        k._deferred.append("/B의 명령")
        k.last_stop = {"kind": "b"}
    assert k._deferred == ["/명령"] and k.last_stop == {"kind": "x"}
    assert b.deferred == ["/B의 명령"] and b.last_stop == {"kind": "b"} and a.last_run_id == 7


def test_history_numbers_are_kept_per_channel(tmp_path):
    from ohbuba import history

    k = _kernel(tmp_path)
    k._history_index["web"] = ["id-web-1", "id-web-2"]
    k._history_index["cli"] = ["id-cli-1"]
    assert history.resolve(k, "1", "web") == "id-web-1" and history.resolve(k, "2", "web") == "id-web-2"
    assert history.resolve(k, "1", "cli") == "id-cli-1" and history.resolve(k, "1") == "id-cli-1"  # 채널을 안 주면 cli
    assert history.resolve(k, "2", "cli") is None  # 웹에서 본 목록 번호가 CLI에서 맞아떨어지지 않는다


def test_hub_and_kernel_are_bound_together_by_one_helper(tmp_path):
    from ohbuba.kernel.context import bind_conversation

    rig = make_rig(tmp_path, [text_response("x")])
    from ohbuba.gateway.hub import Gateway

    k, gw = rig.kernel, Gateway()
    gw.conversation_fn = lambda: k._session.conversation_id  # 허브의 활성 대화는 커널의 활성 대화(A)
    gw.register_conversation(k._session.conversation_id)
    other_id = "other-conv"
    gw.register_conversation(other_id)
    other = ConversationContext(session=SimpleNamespace(session_id="S2", conversation_id=other_id))
    gw.limit_reached = "A의 상한"  # 활성 대화(A)
    with bind_conversation(gw, k, other):
        assert k._active_context() is other and gw.limit_reached is None  # 둘 다 B로 묶였다
        gw.limit_reached = "B의 상한"
        assert _in_thread(lambda: (k._active_context() is not other, gw.limit_reached == "A의 상한"))  == (True, True)
    assert k._active_context() is not other and gw.limit_reached == "A의 상한"  # 풀린 뒤 A로 돌아온다
    assert gw._state_for(other_id).limit_reached == "B의 상한"


def test_token_lock_waits_longer_than_one_refresh_request():
    from ohbuba import auth

    assert auth.LOCK_WAIT_S >= auth.HTTP_TIMEOUT_S + 5  # 앞 갱신이 요청 하나를 끝까지 기다려도 뒤가 잠금 시간 초과로 실패하지 않는다


# ---------------------------------------------------------------- 분리 커밋 1: 장부(지시·결정)를 대화별로(2F-54 PR 8a-2)
def test_ledger_entries_are_kept_per_conversation_without_changing_the_storage_format(tmp_path):
    rig = make_rig(tmp_path, [text_response("x")])
    k, ledger = rig.kernel, rig.ledger
    first = k._session.conversation_id
    ledger.add_user_instruction("A에서 한 지시")
    with k.use_context(_other("S2")):  # 다른 대화(B)의 스레드
        assert ledger.entries(kind="instruction") == []  # A의 지시가 B에 보이지 않는다
        ledger.record_decision("B의 결정")
        assert [e.text for e in ledger.entries(kind="decision")] == ["B의 결정"]
        assert ledger.entries(kind="decision")[0].session_id == "S2"  # 같은 열에 대화별 번호를 쓴다(형식 불변)
    assert [e.text for e in ledger.entries(kind="instruction")] == ["A에서 한 지시"]
    assert ledger.entries(kind="decision") == [] and ledger.session_id == first


def test_a_new_conversation_starts_without_the_previous_conversations_instructions(tmp_path):
    rig = make_rig(tmp_path, [text_response("x")])
    k = rig.kernel
    rig.ledger.add_user_instruction("이전 대화의 지시")
    k.new_conversation()
    assert rig.ledger.entries(kind="instruction") == []


# ---------------------------------------------------------------- 분리 커밋 2: 작업 범위(scope_preset)를 대화별로(2F-54 PR 8a-2)
def _hub_following(k):
    from ohbuba.gateway.hub import Gateway

    gw = Gateway()
    gw.conversation_fn = lambda: k._session.conversation_id  # cli가 하는 연결 그대로
    return gw


def test_a_new_conversation_starts_without_the_chosen_work_scope(tmp_path):
    k = _kernel(tmp_path)
    gw = _hub_following(k)
    assert gw.set_scope_preset("edit_test", "pytest -q") is None
    assert (gw.scope_preset, gw.scope_test_command) == ("edit_test", "pytest -q")
    k.new_conversation()  # /정리와 [새 대화]
    assert (gw.scope_preset, gw.scope_test_command) == ("", "")  # 새 대화는 범위를 다시 고른다(안전한 쪽으로 비움)


def test_work_scope_of_two_conversations_do_not_mix(tmp_path):
    from ohbuba.gateway.hub import Gateway

    k = _kernel(tmp_path)
    gw = Gateway()
    gw.conversation_fn = lambda: k._session.conversation_id
    gw.register_conversation("other-conv")
    gw.set_scope_preset("edit")  # 활성 대화(A)
    with gw.use_state("other-conv"):  # 다른 대화(B)의 스레드: 게이트가 `scope_preset`을 읽는 자리
        assert gw.scope_preset == ""
        gw.set_scope_preset("read")
        assert gw.scope_preset == "read"
    assert gw.scope_preset == "edit"  # A는 그대로
    with gw.use_state("other-conv"):
        assert (gw.scope_preset, gw.scope_test_command) == ("read", "")


def test_the_default_approval_mode_stays_one_per_process(tmp_path):
    k = _kernel(tmp_path)
    gw = _hub_following(k)
    gw.approval_mode = "ask"
    k.new_conversation()
    assert gw.approval_mode == "ask"  # 승인 모드(기본값)는 프로세스 하나(요청한 대로 옮기지 않았다)


def test_only_tidy_carries_the_ledger_to_the_new_conversation(tmp_path):
    rig = make_rig(tmp_path, [text_response("x")])
    k, ledger = rig.kernel, rig.ledger
    ledger.add_user_instruction("말은 짧게")
    assert k.tidy().startswith("대화를 비웠습니다")
    assert [e.text for e in ledger.entries(kind="instruction")] == ["말은 짧게"]  # /정리: 이어받는다
    ledger.add_user_instruction("두 번째 지시")
    k.tidy()  # 이어받은 것을 또 이어받는다
    assert len(ledger.entries(kind="instruction")) == 2
    k.new_conversation()  # [새 대화]는 비운다
    assert ledger.entries(kind="instruction") == []
    ledger.add_user_instruction("새 대화의 지시")
    k.tidy()
    assert [e.text for e in ledger.entries(kind="instruction")] == ["새 대화의 지시"]  # 앞 줄기의 것은 돌아오지 않는다
