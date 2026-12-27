"""설정 화면(웹)에서 저장한 작업 방식 값이 재시작 없이 커널에 반영된다.

도구 목록·지시문을 바꾸는 값은 새 대화부터이고 지금 대화는 그대로다. 나머지는 바로다.
"""

from __future__ import annotations

import pytest

from fakes import FakeClock
from ohbuba.kernel import intent, intent_checks, methods, methods_hooks, signal_hooks
from ohbuba.models.fake import FakeModel, text_response, tool_response
from ohbuba.schedule.scheduler import Scheduler
from ohbuba.schedule.store import ScheduleStore
from test_settings_basic_screen import post
from test_usability import _close, _stack


@pytest.fixture
def stack(tmp_path, ohbuba_home, monkeypatch):
    s = _stack(tmp_path, ohbuba_home, [], monkeypatch, telegram=False)
    (tmp_path / "ws" / "config.py").write_text("x = 0\n", encoding="utf-8")
    (tmp_path / "ws" / "memo.txt").write_text("메모\n", encoding="utf-8")
    yield s
    _close(s)


def save(s, key, value):
    status, got = post(s, "/api/config", {"changes": {key: value}})
    assert status == 200 and got["applied_keys"] == [key] and not got["restart"], got
    assert "재시작 없이" in got["message"]


def script(s, *steps):
    s.kernel._model = FakeModel(list(steps))
    return s.kernel._model


def record(kind):
    return tool_response(("intent_set", {"relation": "새 일", "items": [{"goal": "타임아웃 보기", "type": kind}]}))


def front(s):
    """대화 앞부분: (지시문, 도구 이름)."""
    model = script(s, text_response("네"))
    s.kernel.handle("안녕")
    request = model.requests[0]
    return str(request.messages[0]["content"]), [t["function"]["name"] for t in request.tools]


# ------------------------------------------------------------------ 새 대화부터
@pytest.mark.parametrize("key,value,changed", [
    ("methods.enabled", True, lambda prompt, names, kernel: methods.prompt(True) in prompt),
    ("ask_rules.enabled", True, lambda prompt, names, kernel: intent_checks.ASK_PROMPT in prompt),
    ("gear.enabled", False, lambda prompt, names, kernel: methods_hooks.settings(kernel)[1] is False),
    ("multi_item.enabled", False, lambda prompt, names, kernel: "files_move" not in names),
])
def test_front_of_the_conversation_changes_only_from_the_next_one(stack, key, value, changed):
    before = front(stack)
    assert not changed(*before, stack.kernel)
    save(stack, key, value)
    during = front(stack)
    assert during == before and not changed(*during, stack.kernel)  # 지금 대화는 지시문도 도구 목록도 그대로
    stack.kernel.new_conversation()
    assert changed(*front(stack), stack.kernel)


# ------------------------------------------------------------------ 바로
EDIT = ("files_edit", {"path": "config.py", "start_line": 1, "end_line": 1, "old_text": "x = 0", "new_text": "x = 1"})


def test_read_write_check_off_applies_to_the_current_conversation(stack, tmp_path):
    front(stack)
    save(stack, "read_write_check.enabled", False)
    script(stack, tool_response(("intent_set", {"relation": "새 일", "items": [{"goal": "왜 느린지", "type": "원인 찾기"}]}), EDIT),
           text_response("끝"))
    stack.kernel.handle("왜 느린지 알려 줘")
    assert (tmp_path / "ws" / "config.py").read_text(encoding="utf-8") == "x = 1\n"  # 되돌려 묻지 않고 바로 바꿨다


@pytest.mark.parametrize("enabled,expected", [(True, 1), (False, 0)])
def test_type_check_applies_to_the_current_conversation(stack, enabled, expected):
    front(stack)
    if not enabled:
        save(stack, "type_check.enabled", False)
    script(stack, record("고치기"), text_response("끝"))
    stack.kernel.handle("고쳐 줘")
    rows = stack.observer.db.execute("SELECT detail FROM events WHERE kind = 'type_mismatch'").fetchall()
    assert [r[0] for r in rows] == [f"type={intent.TYPES.index('고치기')}"] * expected


def test_signals_on_applies_to_the_current_conversation(stack, monkeypatch):
    monkeypatch.setattr(signal_hooks, "STALL_READS", 2)
    monkeypatch.setattr(signal_hooks, "STALL_WINDOW", 1)
    read = tool_response(("files_read", {"path": "memo.txt"}))

    def stalled():
        model = script(stack, read, read, text_response("끝"))
        stack.kernel.handle("memo 봐 줘")
        return any("더 찾지 말고" in str(m.get("content")) for m in model.requests[-1].messages)

    assert not stalled()
    save(stack, "signals.enabled", True)
    assert stalled()


def test_resume_follows_the_saved_value_without_restart(stack, ohbuba_home):
    raw = stack.kernel.config.raw
    scheduler = Scheduler(ScheduleStore(ohbuba_home, raw), FakeClock(), raw)  # 서버가 켜질 때 만든 것처럼
    assert scheduler.resume_enabled
    save(stack, "multi_item.enabled", False)
    assert not scheduler.resume_enabled
    assert "multi_item.enabled" in scheduler.resume_stopped("s1")[1]
    save(stack, "multi_item.enabled", True)
    assert scheduler.resume_enabled
