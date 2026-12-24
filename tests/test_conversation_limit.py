"""2F-54 PR 3: 동시 대화 수 설정(limits.max_concurrent_conversations), 대화별 실행 잠금, 대화별 대기열.
상한 2는 이 PR에서 켜지 않는다(설정 값만 허용). 임시 HOME, 가짜 모델, 가짜 채널."""

from __future__ import annotations

import threading

import pytest

from fakes import make_rig
from ohbuba import config_schema, settings_view
from ohbuba.config import Config, load_config
from ohbuba.errors import ConfigError, ConversationBusy
from ohbuba.gateway.events import PROGRESS
from ohbuba.gateway.hub import WAIT_OTHER_TEXT
from ohbuba.gateway.queue import QueuedTask, RunSlots, TaskQueue
from ohbuba.kernel.context import ConversationContext
from ohbuba.kernel.stopcard import RULES
from ohbuba.models.fake import text_response
from test_gateway import make, msg

KEY = "limits.max_concurrent_conversations"


def task(text="t"):
    return QueuedTask("web", "u", text)


# ------------------------------------------------------------------ 설정
def test_setting_defaults_to_1_accepts_1_and_2_and_rejects_the_rest(tmp_path):
    assert Config().max_concurrent_conversations == 1
    assert KEY in config_schema.BY_PATH
    path = tmp_path / "c.yaml"
    for ok in (1, 2):
        path.write_text(f"limits:\n  max_concurrent_conversations: {ok}\n", encoding="utf-8")
        assert load_config(path).max_concurrent_conversations == ok
    for bad in (0, 3, -1):
        path.write_text(f"limits:\n  max_concurrent_conversations: {bad}\n", encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(path)


def test_setting_is_a_limit_kind_advanced_item_and_not_an_auto_suggestion_target():
    assert settings_view.kind_of(KEY) == "limit" and KEY not in settings_view.BASIC_KEYS
    assert KEY not in {r.key for r in RULES.values()}  # 멈춤 제안 카드가 자동으로 올리자고 하지 않는다


def test_cap_2_is_turned_on_in_pr_8b_and_anything_above_is_cut_to_2():
    assert RunSlots(2).cap == 2 and RunSlots(1).cap == 1 and RunSlots(0).cap == 1 and RunSlots(5).cap == 2
    gw, _ = make(max_concurrent=2)
    assert gw.slots.cap == 2


# ------------------------------------------------------------------ 대화별 대기열과 동시 실행 자리
def test_with_cap_1_two_conversations_never_run_at_once_and_the_second_waits_in_its_own_queue():
    slots = RunSlots(1)
    a, b = TaskQueue(2, slots), TaskQueue(2, slots)
    assert a.submit(task("a1")) == TaskQueue.RUN
    assert b.submit(task("b1")) == TaskQueue.QUEUED and b.running is None and b.waiting_for_other
    assert a.submit(task("a2")) == TaskQueue.QUEUED and not a.waiting_for_other  # 자기 대화의 앞 작업을 기다릴 뿐
    assert b.start_next() is None  # 자리가 없으면 올라오지 않는다
    assert slots.active == 1
    a.finish()  # a2가 자기 큐에서 이어받아 자리를 그대로 쓴다
    assert a.running is not None and a.running.text == "a2" and b.running is None and slots.active == 1
    a.finish()
    assert slots.active == 0 and b.start_next().text == "b1" and slots.active == 1  # 자리가 나면 기다리던 대화가 시작
    assert not b.waiting_for_other


def test_waiting_limit_is_per_conversation():
    slots = RunSlots(1)
    a, b = TaskQueue(1, slots), TaskQueue(1, slots)
    assert a.submit(task()) == TaskQueue.RUN and a.submit(task()) == TaskQueue.QUEUED
    assert a.submit(task()) == TaskQueue.BUSY  # a의 대기열은 가득 찼다
    assert b.submit(task()) == TaskQueue.QUEUED  # b의 대기열은 따로라 아직 받는다
    assert b.submit(task()) == TaskQueue.BUSY


def test_queue_without_slots_behaves_as_before():
    q = TaskQueue(1)
    assert [q.submit(task("1")), q.submit(task("2")), q.submit(task("3"))] == [TaskQueue.RUN, TaskQueue.QUEUED, TaskQueue.BUSY]
    assert q.finish().text == "2" and q.finish() is None


def test_over_limit_message_is_shown_instead_of_refusing():
    gw, _ = make()
    from test_gateway import two_channels

    a, _b = two_channels(gw)
    assert gw.slots.try_acquire()  # 다른 대화가 자리를 쓰고 있는 상황
    assert gw.submit(msg("a", "내 차례를 기다려")) == TaskQueue.QUEUED  # 거절하지 않는다
    progress = a.texts(PROGRESS)
    assert progress == [WAIT_OTHER_TEXT] and "다른 대화가 실행 중이라 순서를 기다려요" in WAIT_OTHER_TEXT
    assert gw.queue.running is None and gw.queue.waiting() == 1
    gw.slots.release()
    assert gw.queue.start_next().text == "내 차례를 기다려"


def test_with_one_conversation_the_usual_queue_message_and_run_still_work():
    gw, _ = make()
    from test_gateway import two_channels

    a, _b = two_channels(gw)
    assert gw.submit(msg("a", "1")) == TaskQueue.RUN and gw.submit(msg("a", "2")) == TaskQueue.QUEUED
    assert a.texts(PROGRESS) and WAIT_OTHER_TEXT not in a.texts(PROGRESS)  # 같은 대화의 앞 작업을 기다리는 안내는 그대로
    gw.run_pending(lambda t: None)
    assert gw.slots.active == 0  # 끝나면 자리를 돌려준다


# ------------------------------------------------------------------ 대화별 실행 잠금과 전역 목록 잠금
def test_run_lock_is_per_conversation_and_list_lock_is_separate(tmp_path):
    k = make_rig(tmp_path, [text_response("ok")]).kernel
    first = k.contexts[0]
    other = ConversationContext(session=None)
    assert k._run_lock is first.run_lock and first.run_lock is not other.run_lock  # 대화마다 자기 잠금
    assert k._list_lock is not first.run_lock
    got = []
    with first.run_lock:  # 한 대화가 실행을 잡고 있어도
        def grab():
            got.append(other.run_lock.acquire(timeout=2))
            other.run_lock.release()

        t = threading.Thread(target=grab)
        t.start()
        t.join(3)
    assert got == [True]  # 다른 대화의 잠금은 막히지 않는다


def test_switching_still_refuses_while_running_and_waits_for_the_run_lock_with_cap_1(tmp_path):
    k = make_rig(tmp_path, [text_response("ok")]).kernel
    k._run = object()
    with pytest.raises(ConversationBusy):
        k.new_conversation()  # 상한 1: 실행 중에는 지금처럼 대화를 바꾸지 못한다
    k._run = None
    done = []
    with k._run_lock:  # 작업을 시작하는 순간에는 전환이 끼어들지 못하고 기다린다
        t = threading.Thread(target=lambda: done.append(k.new_conversation()))
        t.start()
        t.join(0.3)
        assert t.is_alive() and not done
    t.join(3)
    assert len(done) == 1
