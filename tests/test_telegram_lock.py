# ruff: noqa: F811
"""감독 6-1 "텔레그램 잠금 준비": 잠금·풀기(직접, 본인 확인 질문)와 "잠갔을 것" 기록. 모델 호출 없음."""

from __future__ import annotations

import io
from argparse import Namespace

import pytest

from fakes import FakeClock
from ohbuba import config_store, telegram_lock
from ohbuba.config import ohbuba_home
from ohbuba.gateway.events import USER_MESSAGE, Event
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.queue import QueuedTask
from ohbuba.gateway.telegram.adapter import LOCKED_TEXT
from ohbuba.safety import signals
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.config_guard import ConfigGuard
from ohbuba.safety.scope import is_a1_protected_path, is_auth_file
from ohbuba.setup_commands import SetupContext, run_local_command
from test_telegram import USER, rig, server  # noqa: F401
from test_web_connect import ConnectRig, _body

PAIRS = [("첫 질문", "Blue Sky"), ("둘째 질문", "일곱")]
ANSWERS = ["blue  sky ", "일곱"]


def _message(text: str, date: float = 2e9) -> dict:
    return {"message": {"date": int(date), "text": text, "from": {"id": USER}, "chat": {"id": USER, "type": "private"}}}


def _cli(action: str, *, answer: bool = False, secrets=(), lines: str = "") -> tuple[int, str]:
    out, typed = io.StringIO(), list(secrets)
    ctx = SetupContext(out=out, inp=io.StringIO(lines), getpass=lambda _prompt: typed.pop(0))
    code = run_local_command("telegram", Namespace(action=action, answer=answer), ctx)
    return code, out.getvalue()


# ------------------------------------------------------------------ 잠금
def test_outside_lock_is_followed_and_stops_only_telegram_work(rig, server):  # noqa: F811
    gw, tg, _clock = rig(lock_state=telegram_lock.is_locked)
    tg.on_stop_work = lambda: gw.stop_channel("telegram")
    assert gw.queue.submit(QueuedTask("telegram", str(USER), "긴 작업")) == "run"
    gw.queue.submit(QueuedTask("telegram", str(USER), "다음 것"))
    gw.queue.submit(QueuedTask("web", None, "웹 것"))
    telegram_lock.lock()  # 다른 터미널이나 웹 화면에서 잠금
    assert tg.handle_update(_message("안녕")) == "locked"
    assert server.texts(USER) == [LOCKED_TEXT]
    assert gw.stop_requested and [t.channel for t in gw.queue.clear_waiting()] == ["web"]
    assert gw.submit(Event(USER_MESSAGE, gw.session_id, "web", payload={"text": "웹은 그대로"})) in ("run", "queued")
    telegram_lock.unlock()
    assert tg.handle_update(_message("다시")) in ("run", "queued")


def test_lock_leaves_web_work_running(rig):  # noqa: F811
    gw, tg, _clock = rig(lock_state=telegram_lock.is_locked)
    tg.on_stop_work = lambda: gw.stop_channel("telegram")
    gw.queue.submit(QueuedTask("web", None, "웹 작업"))
    telegram_lock.lock()
    tg.refresh_lock()
    assert tg.locked and not gw.stop_requested


@pytest.mark.parametrize("text", ["/잠금 해제", "/unlock", "/telegram unlock", "blue sky", "/start 123456"])
def test_telegram_cannot_unlock(rig, text):  # noqa: F811
    _gw, tg, _clock = rig(lock_state=telegram_lock.is_locked)
    telegram_lock.set_questions(PAIRS)
    telegram_lock.lock()
    assert tg.handle_update(_message(text)) == "locked"
    assert tg.locked and telegram_lock.is_locked() and telegram_lock.tries_left() == telegram_lock.MAX_TRIES


# ------------------------------------------------------------------ 본인 확인 질문
def test_answers_must_all_match_and_are_stored_only_as_hashes():
    telegram_lock.set_questions(PAIRS)
    stored = ohbuba_home() / "safety" / "telegram_unlock.json"
    text = stored.read_text(encoding="utf-8")
    assert "Blue Sky" not in text and "blue sky" not in text and telegram_lock.questions() == ["첫 질문", "둘째 질문"]
    assert is_auth_file(str(stored))  # 모델의 파일 도구가 읽지 못한다
    assert is_a1_protected_path(str(stored), ohbuba_home=str(ohbuba_home()), home=str(ohbuba_home().parent))
    telegram_lock.lock()
    assert telegram_lock.unlock_with_answers(["blue sky", "여덟"]) == telegram_lock.WRONG
    assert telegram_lock.unlock_with_answers(["blue sky"]) == telegram_lock.WRONG  # 일부만 답함
    assert telegram_lock.is_locked()
    assert telegram_lock.unlock_with_answers(ANSWERS) == telegram_lock.OK
    assert not telegram_lock.is_locked() and telegram_lock.tries_left() == telegram_lock.MAX_TRIES


def test_three_wrong_tries_leave_only_direct_unlock():
    telegram_lock.set_questions(PAIRS)
    telegram_lock.lock()
    results = [telegram_lock.unlock_with_answers(["x", "y"]) for _ in range(3)]
    assert results == [telegram_lock.WRONG, telegram_lock.WRONG, telegram_lock.EXHAUSTED]
    assert telegram_lock.unlock_with_answers(ANSWERS) == telegram_lock.EXHAUSTED and telegram_lock.is_locked()
    telegram_lock.unlock()
    assert not telegram_lock.is_locked() and telegram_lock.tries_left() == telegram_lock.MAX_TRIES


def test_questions_cannot_be_replaced_while_locked():
    telegram_lock.set_questions(PAIRS)
    telegram_lock.lock()
    with pytest.raises(ValueError):
        telegram_lock.set_questions([("새 질문", "새 답")])
    assert telegram_lock.questions() == ["첫 질문", "둘째 질문"]
    assert telegram_lock.unlock_with_answers([]) == telegram_lock.WRONG


def test_without_questions_answering_does_not_unlock():
    telegram_lock.lock()
    assert telegram_lock.unlock_with_answers([]) == telegram_lock.NONE and telegram_lock.is_locked()


def test_cli_sets_questions_locks_and_unlocks():
    code, out = _cli("questions", lines="첫 질문\n\n", secrets=["답", "답"])
    assert code == 0 and telegram_lock.questions() == ["첫 질문"] and "답" not in telegram_lock._load()["items"][0]["hash"]
    assert _cli("lock")[0] == 0 and telegram_lock.is_locked()
    assert _cli("unlock", answer=True, secrets=["틀림"])[0] == 1 and telegram_lock.is_locked()
    assert _cli("unlock", answer=True, secrets=["답"])[0] == 0 and not telegram_lock.is_locked()
    _cli("lock")
    assert _cli("unlock")[0] == 0 and not telegram_lock.is_locked()


def test_web_locks_answers_and_hides_questions_from_state(tmp_path):
    web = ConnectRig(tmp_path)
    try:
        web.login()
        items = [{"q": q, "a": a} for q, a in PAIRS]
        assert web.post("/api/connect/telegram/questions", {"items": items})[0].status == 200
        assert web.post("/api/connect/telegram/lock")[0].status == 200
        assert telegram_lock.is_locked(web.config_path)
        assert "첫 질문" not in web.req("GET", "/api/connections")[1].decode()
        listed = _body(web.post("/api/connect/telegram/questions/list")[1])
        assert listed["questions"] == ["첫 질문", "둘째 질문"]
        assert web.post("/api/connect/telegram/answer", {"answers": ["x", "y"]})[0].status == 400
        assert telegram_lock.is_locked(web.config_path)
        assert web.post("/api/connect/telegram/answer", {"answers": ANSWERS})[0].status == 200
        assert not telegram_lock.is_locked(web.config_path)
    finally:
        web.close()


def test_config_guard_keeps_an_outside_lock_but_reverts_an_outside_unlock(tmp_path):
    path = tmp_path / "config.yaml"
    config_store.update({"channels.telegram.locked": False}, path=path)
    guard = ConfigGuard(path)
    snap = guard.snapshot()
    path.write_text("channels:\n  telegram:\n    locked: true\n", encoding="utf-8")  # 다른 터미널의 잠금
    assert guard.restore_if_changed(snap) == [] and telegram_lock.is_locked(path)
    snap = guard.snapshot()
    path.write_text("channels:\n  telegram:\n    locked: false\n", encoding="utf-8")  # 도구가 몰래 품
    assert guard.restore_if_changed(snap) == ["channels.telegram.locked"] and telegram_lock.is_locked(path)


# ------------------------------------------------------------------ "잠갔을 것" 기록
def _observe(telegram: bool, classes: set, *, strong: bool = False) -> list[str]:
    recorder = signals.SignalRecorder(AuditLog(ohbuba_home() / "state.db", "s", FakeClock()), lambda: 0.0)
    names = recorder.observe(run_id=1, classes=frozenset(classes), tag_strong=strong, canary=False, telegram=telegram)
    return sorted(n for n in names if n.startswith("wouldlock_"))


@pytest.mark.parametrize(("classes", "strong", "expected"), [
    ({signals.SECRET_READ, signals.SEND}, False, ["wouldlock_secret_send:1"]),
    ({signals.SEND}, True, ["wouldlock_ext_send:1"]),
    ({signals.INSTALL}, True, ["wouldlock_ext_install:1"]),
    ({signals.DELETE}, True, ["wouldlock_ext_delete:1"]),
    ({signals.OUTSIDE_WRITE}, False, ["wouldlock_outside_write:1"]),
    ({signals.SEND, signals.INSTALL, signals.DELETE}, False, []),  # 외부 글도 비밀도 없으면 신호가 아니다
    ({signals.SECRET_READ}, True, []),
])
def test_wouldlock_is_recorded_only_for_the_three_signals(classes, strong, expected):
    assert _observe(True, classes, strong=strong) == expected
    assert _observe(False, classes, strong=strong) == []  # 웹·터미널은 기록하지 않는다


@pytest.mark.parametrize(("channel", "expected"), [("telegram", ["wouldlock_outside_write:1"]), ("web", [])])
def test_gate_passes_the_channel_and_nothing_is_locked(tmp_path, channel, expected):
    from fakes import ScriptedApprover, make_rig
    from ohbuba.models.fake import text_response, tool_response

    steps = [tool_response(("files_edit", {"path": str(tmp_path / "outside.txt"), "start_line": 1, "end_line": 1,
                                          "old_text": "", "new_text": "x"})), text_response("끝")]
    run = make_rig(tmp_path, steps, approver=ScriptedApprover(False))
    run.kernel.turn_origin = (channel, str(USER))
    run.kernel.handle("파일 하나 써 줘")
    assert [r["detail"] for r in run.audit.rows("signal") if r["detail"].startswith("wouldlock_")] == expected
    assert not telegram_lock.is_locked()


def test_stop_channel_on_an_idle_gateway_does_nothing():
    gw = Gateway(clock=FakeClock())
    gw.stop_channel("telegram")
    assert not gw.stop_requested
