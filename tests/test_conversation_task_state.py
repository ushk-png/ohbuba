"""2F-54 PR 1b: 허브의 작업 상태는 작업 상태 객체 하나를 통해서만 오간다(동작 불변). 가짜 시계, 모델 없음."""

from __future__ import annotations

from fakes import FakeClock
from ohbuba.gateway.conv_state import TaskState
from ohbuba.gateway.hub import Gateway

FIELDS = {"_task_wait": "task_wait", "_choices": "choices", "last_choice": "last_choice", "last_reason": "last_reason",
          "last_outcome": "last_outcome", "last_card_id": "last_card_id", "last_channel": "last_channel",
          "stop_requested": "stop_requested", "_stop_task": "stop_task"}


def _gw():
    return Gateway(clock=FakeClock())


def test_exactly_one_task_state():
    gw = _gw()
    assert len(gw.task_states) == 1 and isinstance(gw.task_states[0], TaskState)


def test_state_is_not_stored_on_the_gateway_itself():
    gw = _gw()
    for name in FIELDS:
        assert name not in gw.__dict__, name
        assert isinstance(getattr(Gateway, name), property)


def test_every_read_and_write_goes_through_the_one_state():
    gw = _gw()
    st = gw.task_states[0]
    marker = object()
    for name, field in FIELDS.items():
        old = getattr(gw, name)
        setattr(gw, name, marker)
        assert getattr(st, field) is marker and getattr(gw, name) is marker
        setattr(st, field, old)
        assert getattr(gw, name) is old


def test_begin_task_resets_wait_and_choices_and_keeps_a_stop_aimed_at_this_task():
    gw = _gw()
    gw._choices["c1"] = {"x": 1}
    old_wait = gw._task_wait
    gw.stop_requested = True
    gw.begin_task(None)
    assert gw._choices == {} and gw._task_wait is not old_wait and gw.stop_requested is False
    task = object()
    gw.stop_requested, gw._stop_task = True, task
    gw.begin_task(task)  # type: ignore[arg-type]
    assert gw.stop_requested is True and gw._stop_task is None


def test_bare_shell_still_works():
    gw = Gateway.__new__(Gateway)
    gw.last_outcome = "approved"
    assert len(gw.task_states) == 1 and gw.task_states[0].last_outcome == "approved"
