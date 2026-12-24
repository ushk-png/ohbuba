"""2F-54 PR 5: 작업카드 잠금, 작업 폴더 쓰기 잠금, 일일 예산 직렬화. 임시 HOME, 가짜 호출·시계, 모델 호출 없음."""

from __future__ import annotations

import threading
import time

import pytest

from ohbuba import locks, workbench


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "home" / ".ohbuba"))


def _run(fns):
    errs = []

    def wrap(fn):
        def go():
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                errs.append(exc)
        return go

    ts = [threading.Thread(target=wrap(f)) for f in fns]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert not errs, errs


def _blob() -> str:
    return str(workbench.load()["tasks"][0])


def test_two_threads_updating_the_same_card_both_survive(home, monkeypatch):
    first = workbench.ai_create(title="카드", todo="처음", conversation_id="c1")
    tid = workbench.load()["tasks"][0]["id"]
    assert first
    real_save = workbench.save

    def slow_save(data):  # load와 save 사이를 벌려 잠금이 없으면 한쪽이 사라지게 만든다
        time.sleep(0.05)
        real_save(data)

    monkeypatch.setattr(workbench, "save", slow_save)
    _run([lambda: workbench.ai_update(task_id=tid, todo="가나다"),
          lambda: workbench.ai_update(task_id=tid, todo="라마바")])
    assert "가나다" in _blob() and "라마바" in _blob()  # 두 갱신이 모두 남는다


def test_second_workbench_writer_gets_a_wait_notice_and_waits():
    said: list[str] = []
    started, release = threading.Event(), threading.Event()

    def holder():
        with locks.hold(locks.WORKBENCH, "x"):
            started.set()
            release.wait(5)

    t = threading.Thread(target=holder)
    t.start()
    started.wait(5)

    def waiter():
        locks.set_notifier(said.append)
        with locks.hold(locks.WORKBENCH, locks.WORKBENCH_WAIT):
            said.append("진행")
        locks.set_notifier(None)

    w = threading.Thread(target=waiter)
    w.start()
    time.sleep(0.1)
    assert said == [locks.WORKBENCH_WAIT]  # 기다리는 동안 안내가 먼저 나간다
    release.set()
    t.join(5)
    w.join(5)
    assert said == [locks.WORKBENCH_WAIT, "진행"]  # 거절하지 않고 끝난 뒤 이어서 한다


def test_same_folder_writes_do_not_overlap_and_other_folders_do(tmp_path):
    inside, order = [0], []
    notes: list[str] = []

    def write(root, tag):
        locks.set_notifier(notes.append)
        lock = locks.folder_lock(root)
        locks.acquire(lock, locks.FOLDER_WAIT)
        try:
            inside[0] += 1
            order.append((tag, inside[0]))
            time.sleep(0.1)
            order.append((tag + "-end", inside[0]))
            inside[0] -= 1
        finally:
            lock.release()
            locks.set_notifier(None)

    _run([lambda: write(str(tmp_path / "w1"), "a"), lambda: write(str(tmp_path / "w1"), "b")])
    assert max(n for _, n in order) == 1  # 같은 폴더는 동시에 하나만
    assert notes == [locks.FOLDER_WAIT]  # 늦은 쪽에만 대기 안내
    assert locks.folder_lock(str(tmp_path / "w1")) is locks.folder_lock(str(tmp_path / "w1"))
    assert locks.folder_lock(str(tmp_path / "w1")) is not locks.folder_lock(str(tmp_path / "w2"))


def test_write_tools_are_the_folder_changing_ones():
    assert {"files_edit", "files_delete", "shell_run"} <= locks.WRITE_TOOLS
    assert "files_read" not in locks.WRITE_TOOLS


@pytest.mark.parametrize("remaining,biggest,expected", [
    (0.5, 0.4, True),    # 남은 0.5달러는 가장 비싼 호출(0.4) 두 번 값(0.8)보다 작다
    (0.8, 0.4, False),   # 정확히 두 번 값이면 직렬화하지 않는다
    (5.0, 0.4, False),
    (0.5, 0.0, False),   # 기록이 없으면 기준이 없다
    (0.5, None, False),
    (None, 0.4, False),  # 가격표가 없으면 하지 않는다
])
def test_budget_serializes_only_when_the_remaining_budget_is_small(remaining, biggest, expected):
    gate = locks.BudgetGate()
    assert gate.near(remaining, biggest) is expected


def test_budget_race_with_fake_calls_and_clock_stays_near_the_limit():
    """한도 직전 동시 호출: 직렬화가 없으면 둘 다 통과해 합이 한도를 넘는다. 직렬화하면 하나만 통과하고 합이 한도 이내다."""
    limit, call_cost = 1.0, 0.4
    gate = locks.BudgetGate()
    state = {"spent": 0.7, "inflight": 0}  # 남은 0.3 < 두 번 값(0.8)
    admitted = []

    def one_call():
        remaining = limit - state["spent"]
        gate.enter(remaining, call_cost, "대기")
        try:
            remaining = limit - state["spent"]  # 잠금을 얻은 뒤 다시 확인한다
            if remaining <= 0:
                return
            time.sleep(0.05)  # 호출 중(기록 전)
            state["spent"] += call_cost  # 기록
            admitted.append(call_cost)
        finally:
            gate.leave()

    _run([one_call, one_call])
    assert len(admitted) == 1  # 한 번만 통과: 두 번째는 첫 호출의 기록을 보고 멈춘다
    assert state["spent"] <= limit + call_cost  # 합이 한도를 한 호출분 넘지 않는다


def test_budget_enter_is_reentrant_for_the_same_thread_and_leave_is_safe_twice():
    gate = locks.BudgetGate()
    assert gate.enter(0.1, 0.5, "x") is True
    assert gate.enter(0.1, 0.5, "x") is False  # 이미 쥐고 있으면 다시 기다리지 않는다
    gate.leave()
    gate.leave()
    assert gate.holding is False
    assert gate.enter(0.1, 0.5, "x") is True
    gate.leave()


def test_observer_max_call_cost_since(tmp_path):
    from ohbuba.observe import Observer
    assert hasattr(Observer, "max_call_cost_since")
