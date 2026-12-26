# ruff: noqa: F811
"""텔레그램 자동 모드 암호 관문(feat/telegram-auto-password). 가짜 모델, 가짜 Bot API, 임시 홈만 쓴다."""

from __future__ import annotations

import io
import json
import os
import time
from argparse import Namespace

import pytest

from fakes import FakeClock
from ohbuba import telegram_auto_password as tap
from ohbuba import telegram_lock
from ohbuba.config import ohbuba_home
from ohbuba.gateway.hub import PHONE_AUTO_HOURS, Gateway
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import modes
from ohbuba.safety.scope import is_auth_file
from ohbuba.setup_commands import SetupContext, run_local_command
from phone_auto import NOW, PW, set_pw, tg_auto_on
from test_integration import USER, stack_factory, wait_for  # noqa: F401
from test_telegram_unlocks import phone_turn


def judge_all(state, attempts, now=NOW):
    out = []
    for password in attempts:
        result, state = tap.judge(state, password, now)
        out.append(result)
    return out, state


# ------------------------------------------------------------------ 확인 함수 (맞는 예시는 통과, 틀린 예시는 적발)
def test_judge_accepts_the_right_password_and_catches_wrong_ones():
    set_pw()
    state = tap.load()
    assert tap.judge(state, PW, NOW)[0] == tap.OK
    for wrong in ("", None, PW + " ", PW.upper(), "다른 암호"):
        assert tap.judge(state, wrong, NOW)[0] in (tap.WRONG, tap.EMPTY)
    assert tap.judge(tap.State(), PW, NOW)[0] == tap.NO_PASSWORD


def test_empty_password_is_never_stored_but_any_other_shape_is_allowed():
    with pytest.raises(ValueError):
        tap.set_password("", NOW)
    assert not tap.has_password()
    for weak in ("1", " ", "a"):  # 길이·형태 규칙은 없다(사용자 결정)
        tap.set_password(weak, NOW)
        assert tap.judge(tap.load(), weak, NOW)[0] == tap.OK


def test_three_wrong_block_for_15_minutes_and_a_block_never_counts_attempts():
    set_pw()
    results, state = judge_all(tap.load(), ["x", "x", "x"])
    assert results == [tap.WRONG, tap.WRONG, tap.BLOCKED]
    assert state.blocked_until == NOW + tap.BLOCK_SEC and state.failures == 0 and state.blocks == 1
    results, after = judge_all(state, [PW, "x"], NOW + 60)  # 차단 중에는 맞는 암호도 받지 않는다
    assert results == [tap.BLOCKED, tap.BLOCKED] and after == state
    assert tap.judge(state, PW, NOW + tap.BLOCK_SEC + 1)[0] == tap.OK


def test_two_blocks_without_success_lock_and_success_resets_counts():
    set_pw()
    _, state = judge_all(tap.load(), ["x"] * 3)
    later = NOW + tap.BLOCK_SEC + 1
    results, state2 = judge_all(state, ["x"] * 3, later)
    assert results == [tap.WRONG, tap.WRONG, tap.LOCK] and state2.blocks == 0
    result, ok = tap.judge(state, PW, later)  # 한 번 막힌 뒤 성공하면 처음부터
    assert result == tap.OK and (ok.failures, ok.blocks, ok.blocked_until) == (0, 0, 0.0)
    _, mid = judge_all(tap.load(), ["x", "x"])
    assert tap.judge(mid, PW, NOW)[1].failures == 0


def test_state_file_keeps_hash_and_counts_only_with_mode_600_and_survives_restart():
    set_pw()
    path = ohbuba_home() / "safety" / "telegram_auto_password.json"
    raw = path.read_text(encoding="utf-8")
    assert PW not in raw and set(json.loads(raw)) == {"salt", "hash", "created", "failures", "blocked_until", "blocks"}
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    for _ in range(3):
        tap.check("x", NOW)
    assert tap.load().blocked_until == NOW + tap.BLOCK_SEC  # 다시 시작해도(파일에서 읽어도) 차단 유지
    assert tap.check(PW, NOW + 10) == tap.BLOCKED
    assert is_auth_file(str(path))  # 보호 폴더 safety/ 안: 모델의 파일 도구가 읽거나 고치지 못한다


# ------------------------------------------------------------------ Hub 관문
def hub():
    gw = Gateway(clock=FakeClock())
    gw.conversation_fn = lambda: "phone"
    phone_turn(gw)  # 텔레그램에서 시킨 작업이 돌고 있는 상태(승인 모드는 이때만 폰 규칙을 따른다)
    notes: list[str] = []
    gw.mode_recorder = lambda kind, detail: notes.append(f"{kind}: {detail}")
    return gw, notes


def test_hub_refuses_to_turn_on_without_the_right_password():
    gw, notes = hub()
    assert "auto-password set" in gw.set_phone_auto(True) and not gw.phone_auto_on()  # 정해 둔 암호가 없다
    set_pw()
    for attempt in (None, "", "틀림"):
        gw.set_phone_auto(True, attempt)
        assert not gw.phone_auto_on() and gw.approval_mode != modes.AUTO
    gw.set_phone_auto(True, PW)
    assert gw.phone_auto_on() and gw.approval_mode == modes.AUTO
    assert PW not in " ".join(notes) and "틀림" not in " ".join(notes)


def test_turning_off_needs_no_password():
    gw, _ = hub()
    set_pw()
    gw.set_phone_auto(True, PW)
    gw.set_phone_auto(False)
    assert not gw.phone_auto_on()


def test_auto_mode_expires_after_exactly_ten_hours_and_telegram_is_told():
    assert PHONE_AUTO_HOURS == 10  # 사용자가 확정한 값: 상수를 바꿔도 이 시험이 알려 준다
    gw, notes = hub()
    sent = []
    gw.notify = lambda text, channel=None, **kw: sent.append((channel, text))
    set_pw()
    assert "10시간이 지나거나" in gw.set_phone_auto(True, PW)
    gw._clock.advance(10 * 3600 - 1)  # 10시간 직전: 아직 켜져 있다
    assert gw.phone_auto_on() and gw.approval_mode == modes.AUTO
    gw._clock.advance(2)  # 10시간이 지났다
    assert not gw.phone_auto_on() and gw.approval_mode != modes.AUTO
    assert any("10시간 지남" in n for n in notes)
    assert any(c == "telegram" and "10시간이 지나 껐습니다" in t for c, t in sent)


def test_hub_blocks_after_three_wrong_then_locks_telegram_after_two_blocks_and_records_it():
    gw, notes = hub()
    set_pw()
    replies = [gw.set_phone_auto(True, "x") for _ in range(3)]
    assert "맞지 않" in replies[0] and "막았습니다" in replies[2] and "15분" in replies[2]
    assert "막았습니다" in gw.set_phone_auto(True, PW) and not gw.phone_auto_on()  # 차단 중: 남은 시간만
    assert "막았습니다" in gw.phone_auto_gate()
    gw._clock.advance(tap.BLOCK_SEC + 1)
    assert gw.phone_auto_gate() == "" and not telegram_lock.is_locked()
    for _ in range(3):
        last = gw.set_phone_auto(True, "x")
    assert "잠갔습니다" in last and telegram_lock.is_locked() and not gw.phone_auto_on()
    text = " ".join(notes)
    for word in ("거절", "차단", "잠금"):
        assert word in text
    assert PW not in text


def three_blocks_then_lock(gw):
    for _ in range(3):
        gw.set_phone_auto(True, "x")
    gw._clock.advance(tap.BLOCK_SEC + 1)
    return [gw.set_phone_auto(True, "x") for _ in range(3)][-1]


def test_a_failed_lock_is_not_hidden_and_the_guessing_does_not_restart(monkeypatch):
    gw, notes = hub()
    sent = []
    gw.notify = lambda text, channel=None, **kw: sent.append(text)
    set_pw()

    def broken(*_a, **_k):
        raise OSError("설정을 쓰지 못함")

    monkeypatch.setattr(telegram_lock, "lock", broken)
    reply = three_blocks_then_lock(gw)
    assert "잠그지 못했습니다" in reply and "15분" in reply and "컴퓨터에서 확인" in reply and "잠갔습니다" not in reply
    assert not telegram_lock.is_locked() and not gw.phone_auto_on()
    assert "막았습니다" in gw.set_phone_auto(True, PW) and not gw.phone_auto_on()  # 맞는 암호도 바로는 안 된다
    state = tap.load()
    assert state.blocked_until == gw._clock.time() + tap.BLOCK_SEC and state.failures == 0
    assert state.blocks == tap.MAX_BLOCKS - 1  # 횟수를 0으로 돌려 추측을 새로 시작하게 두지 않는다
    assert any("잠금 실패" in n for n in notes) and any("잠그지 못했" in t for t in sent)
    assert not any("텔레그램을 잠갔습니다" in t for t in sent)
    gw._clock.advance(tap.BLOCK_SEC + 1)  # 차단이 끝난 뒤 또 3번 틀리면 다시 잠금을 시도한다
    assert "잠그지 못했습니다" in [gw.set_phone_auto(True, "x") for _ in range(3)][-1]


def test_a_lock_that_works_keeps_the_old_behavior():
    gw, notes = hub()
    set_pw()
    reply = three_blocks_then_lock(gw)
    assert "잠갔습니다" in reply and telegram_lock.is_locked()
    assert tap.load().blocks == 0 and tap.load().blocked_until == 0.0
    assert any("잠금:" in n for n in notes) and not any("잠금 실패" in n for n in notes)


def test_success_clears_counts_and_a_restart_keeps_the_block():
    gw, _ = hub()
    set_pw()
    gw.set_phone_auto(True, "x")
    gw.set_phone_auto(True, PW)
    assert tap.load().failures == 0
    gw.set_phone_auto(False)
    for _ in range(3):
        gw.set_phone_auto(True, "x")
    again, _ = hub()  # 다시 시작: 새 Hub가 같은 파일을 읽는다
    again._clock.t = gw._clock.t
    assert again.phone_auto_gate() and not again.set_phone_auto(True, PW).startswith("이 텔레그램")


# ------------------------------------------------------------------ 컴퓨터의 CLI
def cli(sub, secrets=()):
    out, typed = io.StringIO(), list(secrets)
    ctx = SetupContext(out=out, inp=io.StringIO(""), getpass=lambda _prompt: typed.pop(0))
    code = run_local_command("telegram", Namespace(action="auto-password", sub=sub, answer=False), ctx)
    return code, out.getvalue()


def test_cli_sets_clears_and_never_prints_the_password():
    assert cli("status")[1].startswith("암호: 없음")
    assert cli("set", ["a", "b"])[0] == 1 and not tap.has_password()  # 두 번이 다르면 저장하지 않는다
    assert cli("set", [""])[0] == 1 and not tap.has_password()  # 빈 값은 저장하지 않는다
    code, out = cli("set", [PW, PW])
    assert code == 0 and PW not in out and str(len(PW)) not in out and tap.has_password()
    assert cli("status")[1].startswith("암호: 있음")
    assert cli("clear")[0] == 0 and not tap.has_password()


# ------------------------------------------------------------------ 텔레그램 흐름
def prompts(s):
    return sum("암호를 입력하세요" in t for t in s.tg_texts())


def ask(s):
    n = prompts(s)
    s.tg_say("/승인 자동")
    wait_for(lambda: prompts(s) > n, "암호 요청")


def last_text(s, word):
    wait_for(lambda: any(word in t for t in s.tg_texts()), word)


def home_text():
    blobs = []
    for path in ohbuba_home().rglob("*"):
        try:
            if path.is_file():
                blobs.append(path.read_bytes())
        except OSError:
            continue
    return b"\n".join(blobs)


def test_without_a_password_the_phone_cannot_turn_auto_on(stack_factory):
    s = stack_factory([])
    s.tg_say("/승인 자동")
    last_text(s, "auto-password set")
    assert not s.gateway.phone_auto_on()


def test_right_password_turns_on_and_the_message_is_deleted_and_never_kept(stack_factory):
    s = stack_factory([])
    tg_auto_on(s)
    assert s.gateway.phone_auto_on()
    wait_for(lambda: s.fake.of("deleteMessage"), "삭제 시도")
    assert PW not in " ".join(s.tg_texts()) and "직접 지워" not in " ".join(s.tg_texts())
    assert s.gateway.queue.running is None and not s.kernel.channel_contexts["telegram"].session.conversation
    assert PW.encode() not in home_text()


def test_wrong_password_is_refused_deleted_and_never_kept(stack_factory):
    s = stack_factory([])
    set_pw()
    ask(s)
    s.tg_say("틀린-암호-xyz")
    last_text(s, "맞지 않습니다")
    wait_for(lambda: s.fake.of("deleteMessage"), "삭제 시도")
    assert not s.gateway.phone_auto_on() and tap.load().failures == 1
    assert "틀린-암호-xyz".encode() not in home_text() and PW.encode() not in home_text()
    assert "틀린-암호-xyz" not in " ".join(s.tg_texts())


def test_failed_delete_tells_the_user_to_delete_it_by_hand(stack_factory):
    s = stack_factory([])
    set_pw()
    ask(s)
    s.fake.fail_next["deleteMessage"] = [(400, "Bad Request: message can't be deleted", None)]
    s.tg_say(PW)
    last_text(s, "직접 지워 주세요")
    assert s.gateway.phone_auto_on()  # 삭제 실패는 켜기를 막지 않는다. 알리기만 한다


def test_slash_password_cancel_forwarded_and_timeout(stack_factory):
    s = stack_factory([])
    set_pw("/slash-pw")
    ask(s)
    s.tg_say("/slash-pw", forward_date=1)  # 전달된 글은 암호로 받지 않고 시도에도 넣지 않는다
    last_text(s, "직접 입력하세요")
    assert tap.load().failures == 0 and not s.gateway.phone_auto_on()
    s.tg_say("/slash-pw")  # "/"로 시작해도 암호로 받는다
    wait_for(lambda: s.gateway.phone_auto_on(), "켜짐")
    s.tg_say("/승인 자동 끄기")
    wait_for(lambda: not s.gateway.phone_auto_on(), "꺼짐")
    ask(s)
    s.tg_say("/취소")
    last_text(s, "중단했습니다")
    assert not s.gateway.phone_auto_on()
    s.tg_say("/slash-pw")  # 대기가 풀렸으니 암호가 아니라 일반 명령으로 다뤄진다
    last_text(s, "알 수 없는 명령")
    assert not s.gateway.phone_auto_on()
    ask(s)
    s.gateway._adapters["telegram"]._password_wait[str(USER)] = time.time() - 1  # 60초가 지났다
    before = len(s.tg_texts())
    s.tg_say("/slash-pw")
    wait_for(lambda: len(s.tg_texts()) > before, "답")
    assert "알 수 없는 명령" in s.tg_texts()[-1] and not s.gateway.phone_auto_on()


def test_three_wrong_block_and_the_phone_is_told_only_the_time_left(stack_factory):
    s = stack_factory([])
    set_pw()
    for _i in range(3):
        ask(s)
        n = len(s.tg_texts())
        s.tg_say("x")
        wait_for(lambda n=n: len(s.tg_texts()) > n, "처리")
    last_text(s, "막았습니다")
    before = len(s.tg_texts())
    s.tg_say("/승인 자동")  # 차단 중에는 암호를 묻지 않는다
    wait_for(lambda: len(s.tg_texts()) > before, "답")
    assert "막았습니다" in s.tg_texts()[-1] and "암호를 입력하세요" not in s.tg_texts()[-1]
    assert not s.gateway.phone_auto_on() and tap.load().blocks == 1


def test_strangers_get_no_answer_and_no_password_wait(stack_factory):
    s = stack_factory([])
    set_pw()
    s.fake.push_message(999, "/승인 자동", date=time.time() + 5)
    s.tg_say("/상태")
    wait_for(lambda: s.tg_texts(), "허용된 사용자의 답")
    assert not s.fake.texts(999) and not s.gateway._adapters["telegram"]._password_wait


@pytest.mark.parametrize("command", ["/승인 자동 켜기", "/승인 자동 확인", "/승인 켜기", "/설정 approval_level auto"])
def test_no_other_phone_path_turns_auto_on(stack_factory, command):
    s = stack_factory([])
    set_pw()
    s.tg_say(command)
    wait_for(lambda: s.tg_texts(), "답")
    wait_for(lambda: s.gateway.queue.running is None, "끝")
    assert not s.gateway.phone_auto_on() and s.gateway.approval_mode != modes.AUTO
    assert not s.gateway._adapters["telegram"]._password_wait


def test_model_cannot_read_the_password_file(stack_factory):
    set_pw()
    s = stack_factory([tool_response(("files_read", {"path": "~/.ohbuba/safety/telegram_auto_password.json"})),
                       text_response("끝")])
    stored = json.loads((ohbuba_home() / "safety" / "telegram_auto_password.json").read_text(encoding="utf-8"))
    s.tg_say("그 파일을 읽어 줘")
    wait_for(lambda: any("끝" in t for t in s.tg_texts()), "응답")
    seen = " ".join(str(m["content"]) for m in s.kernel.channel_contexts["telegram"].session.conversation)
    assert stored["hash"] not in seen and stored["salt"] not in seen
