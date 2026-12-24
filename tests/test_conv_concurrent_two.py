"""2F-54 PR 8b: 상한 2에서 두 대화가 겹쳐 돌 수 있다(커널). 가짜 공급자와 임시 HOME만 쓴다. 상한 1은 이전과 같다."""

from __future__ import annotations

import threading

import pytest

from fakes import make_rig
from ohbuba.config import Config
from ohbuba.errors import ConversationBusy
from ohbuba.kernel.work_contract import Requirement
from ohbuba.models.fake import text_response


def config(cap: int) -> Config:
    raw = Config().raw
    raw["limits"]["max_concurrent_conversations"] = cap
    return Config(raw=raw)


class Router:
    """질문 글에 따라 답하는 가짜 모델: '첫째'는 풀어 줄 때까지 멈춰 있고, 나머지는 바로 답한다."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.seen: list[tuple[str, str]] = []  # (대화 번호, 마지막 사용자 글)
        self._lock = threading.Lock()

    def __call__(self, request):
        last = " ".join(str(m["content"]) for m in request.messages if m["role"] == "user")  # 시스템 상태 줄도 사용자 역할로 붙는다
        with self._lock:
            self.seen.append((request.conv_id, last))
        if "첫째" in last:
            self.started.set()
            assert self.release.wait(20)
            return text_response("첫째 답")
        return text_response("둘째 답")


def rig_with_router(tmp_path, cap):
    rig = make_rig(tmp_path, [], config=config(cap))
    router = Router()
    rig.model.complete = router
    return rig, router


def start_first(rig, router):
    ctx0 = rig.kernel._active_context()

    def work():
        with rig.kernel.use_context(ctx0):
            rig.kernel.handle("첫째 질문")

    t = threading.Thread(target=work)
    t.start()
    assert router.started.wait(20)
    return ctx0, t


def test_with_cap_1_a_new_conversation_is_still_refused_while_one_is_running(tmp_path):
    rig, router = rig_with_router(tmp_path, 1)
    _, t = start_first(rig, router)
    with pytest.raises(ConversationBusy):
        rig.kernel.new_conversation()
    router.release.set()
    t.join(20)
    assert len(rig.kernel.contexts) == 1


def test_with_cap_2_a_new_conversation_starts_beside_the_running_one_and_answers_do_not_mix(tmp_path):
    rig, router = rig_with_router(tmp_path, 2)
    ctx0, t = start_first(rig, router)
    first_cid = ctx0.session.conversation_id
    second_cid = rig.kernel.new_conversation()  # 첫째가 도는 동안 새 대화
    assert second_cid != first_cid and len(rig.kernel.contexts) == 2
    assert rig.kernel.conversation_id == second_cid  # 보는 대화는 새 대화
    rig.kernel.handle("둘째 질문")  # 묶지 않은 스레드는 보는 대화(둘째)로 일한다
    assert any("둘째 질문" in text for _, text in router.seen) and ctx0.run is not None  # 첫째는 아직 도는 중
    router.release.set()
    t.join(20)
    ctx1 = rig.kernel.context_for(second_cid)
    assert ctx0.run is None
    texts0 = [m["content"] for m in ctx0.session.conversation if m["role"] == "assistant"]
    texts1 = [m["content"] for m in ctx1.session.conversation if m["role"] == "assistant"]
    assert texts0 == ["첫째 답"] and texts1 == ["둘째 답"]
    assert ctx0.session.user_texts == ["첫째 질문"] and ctx1.session.user_texts == ["둘째 질문"]
    assert ctx0.session.session_id != ctx1.session.session_id  # 감사·장부·백업 번호도 따로


def test_a_third_conversation_is_refused_while_both_are_running_and_a_live_one_can_be_viewed_again(tmp_path):
    rig, router = rig_with_router(tmp_path, 2)
    ctx0, t = start_first(rig, router)
    first_cid = ctx0.session.conversation_id
    second_cid = rig.kernel.new_conversation()
    ctx1 = rig.kernel.context_for(second_cid)
    ctx1.run = object()  # 둘째도 도는 중이라고 본다
    with pytest.raises(ConversationBusy):
        rig.kernel.new_conversation()
    ctx1.run = None
    rig.kernel.continue_conversation(first_cid)  # 열려 있는 대화는 보는 쪽만 옮긴다(내용을 지우지 않는다)
    assert rig.kernel.conversation_id == first_cid and rig.kernel._active_context() is ctx0
    router.release.set()
    t.join(20)
    assert [m["content"] for m in ctx0.session.conversation if m["role"] == "assistant"] == ["첫째 답"]


def test_the_request_origin_message_is_read_from_each_conversations_own_session(tmp_path):
    rig, router = rig_with_router(tmp_path, 2)
    ctx0, t = start_first(rig, router)
    rig.kernel.new_conversation()
    rig.kernel._session.turn_message = "둘째 대화의 메시지"
    message_fn = rig.kernel._gate._message_fn
    assert message_fn() == "둘째 대화의 메시지"
    with rig.kernel.use_context(ctx0):
        assert message_fn() == "첫째 질문"  # 게이트가 처음 세션이 아니라 지금 묶인 대화의 글을 본다
    router.release.set()
    t.join(20)


def test_id_listeners_hear_about_a_new_context_and_a_rename_of_a_non_first_one(tmp_path):
    rig, router = rig_with_router(tmp_path, 2)
    heard = []
    rig.kernel.conversation_id_listeners.append(lambda old, new: heard.append((old, new)))
    _, t = start_first(rig, router)
    second = rig.kernel.new_conversation()
    assert heard == [(None, second)]
    third = rig.kernel.new_conversation()  # 둘째는 쉬는 중이라 그 자리에서 바뀐다
    assert heard[-1] == (second, third) and len(rig.kernel.contexts) == 2
    router.release.set()
    t.join(20)


# ------------------------------------------------------------------ 허브: 대화마다 작업 스레드
def hub_rig(tmp_path, cap=2):
    from ohbuba.gateway.conv_workers import ConversationWorkers
    from ohbuba.gateway.hub import Gateway

    rig, router = rig_with_router(tmp_path, cap)
    gateway = Gateway(max_concurrent=cap)
    gateway.conversation_fn = lambda: rig.kernel.conversation_id
    gateway.conversations_fn = lambda: [c.session.conversation_id for c in rig.kernel.contexts if c.session is not None]
    rig.kernel.conversation_id_listeners.append(gateway.sync_conversation)
    workers = ConversationWorkers(gateway, rig.kernel, lambda task: rig.kernel.handle(task.text))
    return rig, router, gateway, workers


def pump(workers, until, seconds=20):
    import time

    end = time.time() + seconds
    while time.time() < end:
        workers.step()
        if until():
            return True
        time.sleep(0.02)
    return False


def test_two_conversations_run_at_the_same_time_through_the_hub_and_a_third_task_waits(tmp_path):
    from ohbuba.gateway.queue import QueuedTask, TaskQueue

    rig, router, gateway, workers = hub_rig(tmp_path)
    first = rig.kernel.conversation_id
    assert gateway.queue.submit(QueuedTask("web", "u", "첫째 질문")) == TaskQueue.RUN
    assert pump(workers, router.started.is_set)
    second = rig.kernel.new_conversation()  # 첫째가 도는 중에 새 대화(허브 상태가 따로 생긴다)
    assert gateway.queue is not gateway._state_for(first).queue  # 보는 대화의 대기열은 새 대화의 것
    assert gateway.queue.submit(QueuedTask("web", "u", "둘째 질문")) == TaskQueue.RUN  # 자리 2개라 바로 시작
    ctx1 = rig.kernel.context_for(second)
    assert pump(workers, lambda: ctx1.session.conversation and gateway.queue.running is None)
    assert gateway._state_for(first).queue.running is not None  # 첫째는 아직 도는 중(둘째는 이미 끝남)
    third = rig.kernel.new_conversation()  # 둘째는 쉬는 중이라 그 자리에서 바뀐다
    assert third != second
    router.release.set()
    ctx0 = rig.kernel.context_for(first)
    assert pump(workers, lambda: ctx0.run is None and gateway._state_for(first).queue.running is None)
    assert [m["content"] for m in ctx0.session.conversation if m["role"] == "assistant"] == ["첫째 답"]


def test_the_third_running_task_waits_for_a_slot_and_starts_when_one_frees(tmp_path):
    from ohbuba.gateway.queue import QueuedTask, TaskQueue

    rig, router, gateway, workers = hub_rig(tmp_path)
    first = rig.kernel.conversation_id
    gateway.queue.submit(QueuedTask("web", "u", "첫째 질문"))
    assert pump(workers, router.started.is_set)
    rig.kernel.new_conversation()
    slot_hold = gateway.slots.try_acquire()  # 두 번째 자리를 다른 일이 쓰는 중이라고 본다
    assert slot_hold and gateway.queue.submit(QueuedTask("web", "u", "둘째 질문")) == TaskQueue.QUEUED
    assert gateway.queue.waiting_for_other
    gateway.slots.release()  # 자리가 나면
    assert pump(workers, lambda: gateway.queue.running is None and gateway.queue.waiting() == 0)  # 기다리던 작업이 시작되어 끝난다
    router.release.set()
    assert pump(workers, lambda: gateway._state_for(first).queue.running is None)


def test_stopping_one_conversation_leaves_the_other_alone(tmp_path):
    from ohbuba.gateway.queue import QueuedTask

    rig, router, gateway, workers = hub_rig(tmp_path)
    first = rig.kernel.conversation_id
    gateway.queue.submit(QueuedTask("web", "u", "첫째 질문"))
    assert pump(workers, router.started.is_set)
    second = rig.kernel.new_conversation()
    gateway.request_stop(conversation_id=second)
    assert gateway._state_for(second).stop_requested and not gateway._state_for(first).stop_requested
    router.release.set()
    assert pump(workers, lambda: gateway._state_for(first).queue.running is None)
    assert not gateway._state_for(first).stop_requested  # 첫째는 중지 영향 없이 끝났다


@pytest.mark.serial  # 웹 화면이 8초 안에 켜져야 한다
def test_run_web_with_cap_2_runs_two_conversations_at_once(tmp_path):
    import argparse
    import io
    import re
    import time

    from ohbuba.gateway.cards import ApprovalPolicy
    from ohbuba.gateway.events import USER_MESSAGE, Event
    from ohbuba.gateway.hub import Gateway
    from ohbuba.gateway.web.run import run_web

    def wait(cond, what, seconds=20):
        end = time.time() + seconds
        while time.time() < end:
            if cond():
                return
            time.sleep(0.05)
        raise AssertionError(f"기다리다 멈춤: {what}")

    cfg = config(2)
    gw = Gateway(policy=ApprovalPolicy(), max_concurrent=2)
    rig = make_rig(tmp_path, [], config=cfg, approver=gw)
    router = Router()
    rig.model.complete = router
    gw.conversation_fn = lambda: rig.kernel.conversation_id
    gw.conversations_fn = lambda: [c.session.conversation_id for c in rig.kernel.contexts if c.session is not None]
    out, err, stop = io.StringIO(), io.StringIO(), threading.Event()
    ns = argparse.Namespace(lan=False, port=0, config=None, config_sub=None)
    thread = threading.Thread(target=lambda: run_web(ns, cfg, gw, rig.kernel, rig.observer, rig.audit, rig.session,
                                                     out, err, until=stop), daemon=True)
    thread.start()
    try:
        wait(lambda: re.search(r"웹 화면이 켜졌습니다", out.getvalue()), "웹 화면 시작")
        first = rig.kernel.conversation_id
        assert gw.submit(Event(USER_MESSAGE, "s", "web", "web-local", {"text": "첫째 질문"})) == "run"
        wait(router.started.is_set, "첫째 시작")
        second = rig.kernel.new_conversation()
        assert gw.submit(Event(USER_MESSAGE, "s", "web", "web-local", {"text": "둘째 질문"})) == "run"
        ctx1 = rig.kernel.context_for(second)
        wait(lambda: any(m["role"] == "assistant" for m in ctx1.session.conversation), "둘째 답")  # 첫째가 도는 동안 끝난다
        assert rig.kernel.context_for(first).run is not None
        router.release.set()
        wait(lambda: rig.kernel.context_for(first).run is None, "첫째 끝")
        assert [m["content"] for m in rig.kernel.context_for(first).session.conversation if m["role"] == "assistant"] == ["첫째 답"]
        assert thread.is_alive()
    finally:
        router.release.set()
        stop.set()
        thread.join(10)


def test_reads_secret_values_and_requirements_stay_in_their_own_real_context_while_both_run(tmp_path):
    """교차 시험(일부): 실제로 컨텍스트가 둘일 때 읽은 글 창·비밀 값·요구사항·허용 장부가 서로 안 보인다."""
    rig, router = rig_with_router(tmp_path, 2)
    ctx0, t = start_first(rig, router)
    second = rig.kernel.new_conversation()
    ctx1 = rig.kernel.context_for(second)
    sent = "이 문장은 첫째 대화에서만 읽은 이십 글자를 넘는 문장입니다"
    value = "zx9kq2mptr7vlw3"
    with rig.kernel.use_context(ctx0):
        rig.kernel._leak.note("files_read(a.md)", sent)
        rig.kernel._gate._secrets.note(".env", f"API_KEY={value}")
        ctx0.session.requirements = (Requirement(1, "첫째 요구"),)
    with rig.kernel.use_context(ctx1):
        assert rig.kernel._leak.check(sent, []) == []
        assert rig.kernel._gate._secrets.check(f"https://x.example/p?c={value}", []) == []
        assert ctx1.session.requirements == ()
    with rig.kernel.use_context(ctx0):
        assert rig.kernel._leak.check(sent, []) and rig.kernel._gate._secrets.check(f"https://x.example/p?c={value}", [])
    assert ctx0.env is not ctx1.env and ctx0.env.backup is not ctx1.env.backup and ctx0.session.workspace is not ctx1.session.workspace
    router.release.set()
    t.join(20)
