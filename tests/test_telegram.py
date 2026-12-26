"""C3 Telegram: 가짜 Bot API 서버로 확인하는 통과 기준(실제 Telegram에 접속하지 않는다)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from fake_telegram import BOT_USERNAME, FAKE_TOKEN, FakeBotApi
from fakes import FakeClock
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import SecurityDecl
from ohbuba.gateway.telegram import (
    TELEGRAM_CAPABILITIES,
    BotApi,
    Pairing,
    TelegramAdapter,
    TelegramError,
    connect_telegram,
    deep_link,
)
from ohbuba.gateway.telegram.adapter import (
    LOCKED_TEXT,
    MORE_TEXT,
    PAIRED_TEXT,
    UNSUPPORTED_MEDIA_TEXT,
    UNWIRED_COMMAND_TEXT,
    home_to_tilde,
)
from ohbuba.kernel.exit import Response
from ohbuba.safety.approval import Card, action_hash
from ohbuba.safety.secrets import redact

USER = 4242  # 시험용 가짜 사용자 숫자 ID
STRANGER = 9999
KEY = "xai-" + "Qw3Er4Ty" * 5


@pytest.fixture
def server():
    fake = FakeBotApi()
    yield fake
    fake.close()


@pytest.fixture
def rig(server, tmp_path):
    made: list[TelegramAdapter] = []

    def build(*, allowed=(USER,), policy=None, clock=None, sleeps=None, prepare=True, **kw):
        clock = clock or FakeClock()

        def sleep(sec: float) -> None:
            if sleeps is not None:
                sleeps.append(sec)
            clock.advance(sec)

        gw = Gateway(clock=clock, policy=policy or ApprovalPolicy())
        api = BotApi(FAKE_TOKEN, base_url=server.base_url, clock=clock, sleep=sleep)
        kw.setdefault("pairing", Pairing(clock))
        tg = TelegramAdapter(api, clock=clock, allowed_user_ids=allowed, poll_timeout=0, typing_every_sec=60,
                             download_dir=tmp_path / "dl", **kw)
        made.append(tg)
        connect_telegram(gw, tg)
        if prepare:
            tg.bind(gw)
            tg.prepare()
            gw.started_at = clock.time()
        return gw, tg, clock

    yield build
    for tg in made:
        tg.stop()


def card_for(risk="warning", tool="shell_run", args=None) -> Card:
    args = args or {"command": "ls"}
    return Card(title="목록 보기", tool=tool, command_text="ls", impact="없음", reversible="예", reasons=["시험"],
                action_hash=action_hash(tool, args), args=args, risk=risk)


def wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def ask_in_thread(gw, card):
    out: dict = {}
    card.decided = True  # 게이트가 띄운 카드처럼: 텔레그램 기본(고위험만 확인)이 다시 거르지 않는다
    gw._origin = "telegram"  # 폰에서 시킨 작업의 카드(컴퓨터에서 시킨 작업의 카드는 폰에 가지 않는다)
    th = threading.Thread(target=lambda: out.setdefault("ok", gw.ask(card)), daemon=True)
    th.start()
    return th, out


def card_message(server):
    assert wait_for(lambda: any("승인 요청" in p["text"] for p in server.of("sendMessage")))
    return next(p for p in server.of("sendMessage") if "승인 요청" in p["text"])


# ------------------------------------------------------------------ 등록과 능력
def test_registered_by_name_with_low_trust_and_declared_capabilities(rig):
    gw, tg, _ = rig()
    entry = gw.channels.get("telegram")
    assert entry.declared and entry.security.trust == "low"
    assert gw.trust_of("telegram") == "low"
    assert entry.capabilities.approval_buttons and entry.capabilities.file_receive
    assert entry.capabilities.max_message_chars == 4096 and not entry.capabilities.blocking_approval
    assert entry.capabilities is TELEGRAM_CAPABILITIES
    assert gw.channels.warnings == []


# ------------------------------------------------------------------ 허용 목록, 그룹
def test_outsider_message_is_ignored_without_reply(rig, server):
    gw, tg, clock = rig()
    server.push_message(STRANGER, "안녕", date=clock.time())
    tg.poll_once()
    assert server.texts() == [] and gw.queue.running is None
    assert tg.ignored == 1


def test_group_messages_are_ignored_even_from_allowed_user(rig, server):
    gw, tg, clock = rig()
    server.push_message(USER, "안녕", date=clock.time(), chat_type="group", chat_id=-100)
    tg.poll_once()
    assert server.texts() == [] and gw.queue.running is None


def test_allowed_user_message_reaches_queue_and_reply_goes_back(rig, server):
    gw, tg, clock = rig()
    server.push_message(USER, "안녕", date=clock.time())
    tg.poll_once()
    task = gw.queue.running
    assert task.channel == "telegram" and task.user_id == str(USER) and task.text == "안녕"
    assert wait_for(lambda: server.of("sendChatAction"))  # 입력 중 표시
    gw.run_pending(lambda t: gw.deliver(Response("answer", "반가워요", "")))
    assert server.texts(USER) == ["반가워요"]


# ------------------------------------------------------------------ 페어링
def test_pairing_adds_user_once_and_code_is_never_sent(rig, server):
    gw, tg, clock = rig(allowed=())
    code = tg.pairing.new_code()
    assert len(code) == 6 and code.isdigit()
    assert deep_link(BOT_USERNAME, code) == f"https://t.me/{BOT_USERNAME}?start={code}"
    paired: list[str] = []
    tg.on_paired = paired.append
    server.push_message(USER, f"/start {code}", date=clock.time())
    server.push_message(STRANGER, f"/start {code}", date=clock.time())  # 같은 코드 재사용
    tg.poll_once()
    assert paired == [str(USER)] and tg.allowed_user_ids == [str(USER)]
    assert gw._allowed["telegram"] == {str(USER)}
    assert server.texts(USER) == [PAIRED_TEXT] and server.texts(STRANGER) == []
    assert all(code not in t for t in server.texts())


def test_pairing_code_expires_after_five_minutes(rig, server):
    gw, tg, clock = rig(allowed=())
    code = tg.pairing.new_code()
    clock.advance(300)
    assert tg.handle_update({"message": {"date": int(clock.time()), "text": f"/start {code}",
                                         "from": {"id": USER}, "chat": {"id": USER, "type": "private"}}}) == "expired"
    assert tg.allowed_user_ids == [] and server.texts() == []


def test_pairing_code_discarded_after_three_failures(rig, server):
    gw, tg, clock = rig(allowed=())
    code = tg.pairing.new_code()
    wrong = "000000" if code != "000000" else "111111"
    results = []
    for guess in (wrong, wrong, wrong, code):
        results.append(tg.handle_update({"message": {"date": int(clock.time()), "text": f"/start {guess}",
                                                     "from": {"id": STRANGER},
                                                     "chat": {"id": STRANGER, "type": "private"}}}))
    assert results == ["wrong", "wrong", "discarded", "none"]
    assert tg.allowed_user_ids == [] and server.texts() == [] and tg.pair_failures == 4


def test_deep_link_rejects_bad_start_parameter():
    with pytest.raises(ValueError):
        deep_link(BOT_USERNAME, "a b")
    with pytest.raises(ValueError):
        deep_link(BOT_USERNAME, "x" * 65)


# ------------------------------------------------------------------ 승인 카드
def test_approve_button_carries_only_card_id_and_approves(rig, server):
    gw, tg, clock = rig()
    card = card_for()
    th, out = ask_in_thread(gw, card)
    msg = card_message(server)
    buttons = msg["reply_markup"]["inline_keyboard"][0]
    approve = buttons[0]["callback_data"]
    card_id = approve.split(":", 1)[1]
    assert approve == f"a:{card_id}" and buttons[1]["callback_data"] == f"d:{card_id}"
    assert len(approve.encode()) <= 64 and card.action_hash not in approve
    assert card.action_hash[:8] in msg["text"]
    server.push_callback(USER, approve)
    tg.poll_once()
    th.join(5)
    assert out["ok"] is True
    edit = server.of("editMessageText")[-1]
    assert edit["reply_markup"] == {"inline_keyboard": []} and "승인됨" in edit["text"]
    assert "승인했습니다" in server.of("answerCallbackQuery")[-1]["text"]


def test_outsider_callback_is_ignored(rig, server):
    gw, tg, clock = rig()
    th, out = ask_in_thread(gw, card_for())
    approve = card_message(server)["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    server.push_callback(STRANGER, approve)
    tg.poll_once()
    assert server.of("answerCallbackQuery") == [] and "ok" not in out
    server.push_callback(USER, "d:" + approve.split(":", 1)[1])
    tg.poll_once()
    th.join(5)
    assert out["ok"] is False


def test_expired_card_is_rejected(rig, server):
    gw, tg, clock = rig()
    th, out = ask_in_thread(gw, card_for())
    approve = card_message(server)["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    clock.advance(901)  # 기본 만료 15분(2F-28)
    th.join(5)
    assert out["ok"] is False
    assert any("만료됨" in e["text"] for e in server.of("editMessageText"))
    server.push_callback(USER, approve)
    tg.poll_once()
    assert "시간이 지나" in server.of("answerCallbackQuery")[-1]["text"]


def test_high_risk_card_has_no_buttons_and_forged_approval_is_rejected(rig, server):
    gw, tg, clock = rig(policy=ApprovalPolicy(approve_high_risk_telegram=False))
    th, out = ask_in_thread(gw, card_for(risk="high"))
    msg = card_message(server)
    assert "reply_markup" not in msg and "컴퓨터에서 확인해 주세요" in msg["text"]
    card_id = next(iter(gw.broker._cards))
    server.push_callback(USER, f"a:{card_id}")  # 버튼이 없어도 직접 만든 콜백
    tg.poll_once()
    assert "고위험" in server.of("answerCallbackQuery")[-1]["text"] and "ok" not in out
    server.push_callback(USER, f"d:{card_id}")
    tg.poll_once()
    th.join(5)
    assert out["ok"] is False


def test_high_risk_card_is_approved_from_the_phone_by_default(rig, server):
    gw, tg, clock = rig()
    th, out = ask_in_thread(gw, card_for(risk="high"))
    msg = card_message(server)
    assert "컴퓨터에서 확인" not in msg["text"]
    server.push_callback(USER, msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"])
    tg.poll_once()
    th.join(5)
    assert out["ok"] is True


def test_long_high_risk_card_is_sent_whole_with_buttons_only_on_the_last_message(rig, server):
    gw, tg, clock = rig()
    card = card_for(risk="high")
    card.command_text = "\n".join(f"삭제 대상 {n:04d}" for n in range(1000))  # 4096자를 넘는다
    card.diff = [f"-줄 {n:02d}" for n in range(30)]
    card.dry_run = "결" * 1500 + "끝표시"
    card.items = [{"label": f"항목-{n}"} for n in range(25)]
    th, out = ask_in_thread(gw, card)
    assert wait_for(lambda: any("reply_markup" in p for p in server.of("sendMessage")))
    sent = server.of("sendMessage")
    assert len(sent) > 1 and all("reply_markup" not in p for p in sent[:-1])
    whole = "\n".join(p["text"] for p in sent)
    assert all(f"삭제 대상 {n:04d}" in whole for n in range(1000))
    assert "-줄 29" in whole and "끝표시" in whole and "항목-24" in whole and "해시 앞 8자" in whole
    server.push_callback(USER, sent[-1]["reply_markup"]["inline_keyboard"][0][1]["callback_data"])
    tg.poll_once()
    th.join(5)
    assert out["ok"] is False
    edit = server.of("editMessageText")[-1]
    assert edit["reply_markup"] == {"inline_keyboard": []} and edit["text"].startswith(sent[-1]["text"])


def test_external_card_needs_hash_prefix_when_configured(rig, server):
    gw, tg, clock = rig(policy=ApprovalPolicy(confirm_hash_chars=4))
    card = card_for(risk="external", tool="git_push", args={"remote": "origin"})
    th, out = ask_in_thread(gw, card)
    approve = card_message(server)["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    server.push_callback(USER, approve)
    tg.poll_once()
    assert "해시 앞 4자" in server.texts(USER)[-1]
    wrong = "zzzz" if card.action_hash[:4] != "zzzz" else "yyyy"
    server.push_message(USER, wrong, date=clock.time())
    tg.poll_once()
    assert "맞지 않습니다" in server.texts(USER)[-1] and "ok" not in out
    server.push_callback(USER, approve)
    server.push_message(USER, card.action_hash[:4], date=clock.time())
    tg.poll_once()
    th.join(5)
    assert out["ok"] is True and gw.queue.running is None  # 확인 입력은 작업으로 들어가지 않는다


def test_hash_input_window_closes_after_timeout(rig, server):
    gw, tg, clock = rig(policy=ApprovalPolicy(confirm_hash_chars=4))
    card = card_for(risk="external", tool="git_push", args={"remote": "origin"})
    th, out = ask_in_thread(gw, card)
    approve = card_message(server)["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    server.push_callback(USER, approve)
    tg.poll_once()
    clock.advance(121)
    server.push_message(USER, card.action_hash[:4], date=clock.time())
    tg.poll_once()
    assert "ok" not in out and gw.queue.running is not None  # 2분이 지나면 일반 메시지
    server.push_callback(USER, "d:" + approve.split(":", 1)[1])
    tg.poll_once()
    th.join(5)


# ------------------------------------------------------------------ 나눠 보내기, 가리기, 속도 제한
def test_long_reply_is_split_and_secret_on_boundary_is_masked(rig, server):
    gw, tg, clock = rig()
    server.push_message(USER, "길게", date=clock.time())
    tg.poll_once()
    text = "가" * 4090 + KEY + "나" * 3000  # 가리지 않으면 키가 4096자 경계에 걸친다
    gw.run_pending(lambda t: gw.deliver(Response("answer", text, "")))
    sent = server.texts(USER)
    # A2 6.1(사용자 결정): 한 조각은 '한 번에 보낼 양'(기본 3,500자)까지
    assert len(sent) == 3 and all(len(s) <= 3500 for s in sent)
    assert all("Qw3Er4Ty" not in s and "xai-" not in s for s in sent)
    assert "[비밀:xai키]" in "".join(sent)


def test_more_than_max_parts_sends_front_and_notice(rig, server):
    gw, tg, clock = rig(max_parts=5)
    server.push_message(USER, "아주 길게", date=clock.time())
    tg.poll_once()
    text = "\n".join("라" * 4000 for _ in range(7))
    gw.run_pending(lambda t: gw.deliver(Response("answer", text, "")))
    sent = server.texts(USER)
    assert len(sent) == 5 and sent[-1].endswith(MORE_TEXT) and all(len(s) <= 4096 for s in sent)


def test_sends_are_spaced_one_per_second_and_follow_429_retry_after(rig, server):
    sleeps: list[float] = []
    gw, tg, clock = rig(sleeps=sleeps)
    server.push_message(USER, "셋", date=clock.time())
    tg.poll_once()
    server.fail_next["sendMessage"] = [(429, "Too Many Requests: retry after 3", 3)]
    text = "\n".join("마" * 4000 for _ in range(3))
    gw.run_pending(lambda t: gw.deliver(Response("answer", text, "")))
    assert len(server.texts(USER)) == 4 and len(server.rejected) == 1  # A2 6.1: 4,000자 줄 셋이 3,500자 조각 넷이 된다
    assert 3 in sleeps  # 429가 알려 준 시간
    assert sum(1 for s in sleeps if 0.99 <= s <= 1.0) >= 2  # 같은 채팅에 초당 1건


def test_home_path_is_replaced_in_outgoing_text(rig, server):
    gw, tg, clock = rig()
    home = str(Path.home())
    assert home_to_tilde(f"{home}/proj/a.py") == "~/proj/a.py"
    server.push_message(USER, "경로", date=clock.time())
    tg.poll_once()
    gw.run_pending(lambda t: gw.deliver(Response("answer", f"파일: {home}/proj/a.py", "")))
    assert server.texts(USER) == ["파일: ~/proj/a.py"]


# ------------------------------------------------------------------ /잠금
def test_lock_command_rules(rig, server):
    gw, tg, clock = rig()
    locks: list[bool] = []
    tg.on_lock = locks.append
    th, out = ask_in_thread(gw, card_for())
    approve = card_message(server)["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    server.push_message(USER, "/잠금", date=clock.time())
    tg.poll_once()
    assert tg.locked and locks == [True] and "잠갔습니다" in server.texts(USER)[-1]
    before = len(server.texts())
    clock.advance(60)
    server.push_message(USER, "이거 해줘", date=clock.time())
    server.push_callback(USER, approve)  # 잠금 중 승인 버튼은 거부
    server.push_message(STRANGER, "안녕", date=clock.time())
    tg.poll_once()
    assert len(server.texts()) == before and gw.queue.running is None and "ok" not in out
    clock.advance(600)
    server.push_message(USER, "아직?", date=clock.time())
    server.push_message(USER, "또", date=clock.time())
    tg.poll_once()
    assert server.texts(USER)[before:] == [LOCKED_TEXT]  # 10분에 한 번만
    gw.broadcast("progress", {"text": "진행 중"})
    assert server.texts(USER)[before:] == [LOCKED_TEXT]  # 잠금 중에는 내보내지 않는다
    assert server.texts(STRANGER) == []
    tg.unlock()
    server.push_callback(USER, "d:" + approve.split(":", 1)[1])
    tg.poll_once()
    th.join(5)
    assert out["ok"] is False


# ------------------------------------------------------------------ 밀린 업데이트
def test_backlog_is_dropped_on_start(rig, server):
    clock = FakeClock()
    for i in range(3):
        server.push_message(USER, f"옛 명령 {i}", date=clock.time() - 3600)
    gw, tg, _ = rig(clock=clock)
    assert server.of("getUpdates")[0]["offset"] == -1
    assert tg.poll_once() == 0 and gw.queue.running is None
    server.push_message(USER, "지금 메시지", date=clock.time())
    tg.poll_once()
    assert gw.queue.running.text == "지금 메시지"


def test_message_dated_before_start_is_dropped(rig, server):
    gw, tg, clock = rig()
    server.push_message(USER, "늦게 도착한 옛 메시지", date=clock.time() - 60)
    tg.poll_once()
    assert gw.queue.running is None and gw.ignored == 1


# ------------------------------------------------------------------ 첨부, 명령, 그 밖의 형식
def test_document_is_passed_as_attachment_object(rig, server):
    gw, tg, clock = rig()
    server.files["doc1"] = b"hello"
    server.push_message(USER, date=clock.time(), caption="읽어줘",
                        document={"file_id": "doc1", "file_name": "../note.txt", "file_size": 5,
                                  "mime_type": "text/plain"})
    tg.poll_once()
    task = gw.queue.running
    assert task.text == "읽어줘" and len(task.attachments) == 1
    att = task.attachments[0]
    assert att.name == "../note.txt" and att.kind == "document" and att.size == 5 and att.mime == "text/plain"
    path = Path(att.path)
    assert path.read_bytes() == b"hello" and "note" not in path.name  # 임시 이름은 원래 이름을 쓰지 않는다


def test_too_large_file_is_refused_without_download_and_voice_is_unsupported(rig, server):
    gw, tg, clock = rig()
    server.push_message(USER, date=clock.time(),
                        document={"file_id": "big", "file_name": "big.pdf", "file_size": 21 * 1024 * 1024})
    server.push_message(USER, date=clock.time(), voice={"file_id": "v1", "duration": 1})
    tg.poll_once()
    assert server.of("getFile") == [] and gw.queue.running is None
    texts = server.texts(USER)
    assert "Telegram은 20MB까지" in texts[0] and texts[1] == UNSUPPORTED_MEDIA_TEXT


def test_a_lower_configured_limit_is_named_as_such(rig, server):
    gw, tg, clock = rig()
    tg.max_file_bytes = 1024 * 1024
    server.push_message(USER, date=clock.time(), document={"file_id": "b", "file_name": "b.pdf", "file_size": 2 * 1024 * 1024})
    tg.poll_once()
    assert server.of("getFile") == [] and "최대 1MB" in server.texts(USER)[0]


def test_commands_use_the_registry_and_lock_is_local(rig, server):
    gw, tg, clock = rig()
    server.push_message(USER, "/상태", date=clock.time())
    tg.poll_once()
    assert server.texts(USER)[-1] == UNWIRED_COMMAND_TEXT
    gw.commands.register("상태", lambda args, **kw: "상태 요약", security=SecurityDecl("low", "low", False))
    server.push_message(USER, "/상태", date=clock.time())
    server.push_message(USER, "/없는명령", date=clock.time())
    tg.poll_once()
    assert server.texts(USER)[-2] == "상태 요약" and "알 수 없는 명령" in server.texts(USER)[-1]
    assert gw.queue.running is None


# ------------------------------------------------------------------ 토큰, 폴링 스레드
def test_token_never_appears_in_errors_or_repr(rig, server):
    api = BotApi("wrong-token-for-tests-1234", base_url=server.base_url)
    with pytest.raises(TelegramError) as info:
        api.call("getMe")
    assert info.value.code == 401 and "wrong-token" not in str(info.value)
    assert "wrong-token" not in repr(api) and "wrong-token" not in redact("x wrong-token-for-tests-1234 y")
    dead = BotApi("another-fake-token-5678", base_url="http://127.0.0.1:9")
    with pytest.raises(TelegramError) as info:
        dead.call("getMe", timeout=1)
    assert info.value.code == 0 and "another-fake" not in str(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_bad_token_marks_channel_error_without_stopping_gateway(rig, server):
    clock = FakeClock()
    gw = Gateway(clock=clock)
    tg = TelegramAdapter(BotApi("wrong-token-for-tests-1234", base_url=server.base_url), clock=clock)
    connect_telegram(gw, tg)
    gw.start()
    assert gw.status["telegram"] == "error" and gw.errors == [("telegram", "TelegramError")]


def test_polling_thread_receives_and_stops(rig, server):
    gw, tg, clock = rig(prepare=False)
    tg.start(gw)
    gw.started_at = clock.time()
    server.push_message(USER, "스레드로", date=clock.time())
    assert wait_for(lambda: gw.queue.running is not None)
    tg.stop()
    assert tg.status == "stopped" and gw.queue.running.text == "스레드로"


def test_polling_keeps_retrying_through_a_long_network_outage(rig, server):
    """받기가 열 번 넘게 실패해도(노트북 잠자기·와이파이 끊김) 포기하지 않고, 회복하면 다시 받는다(점검A 5)."""
    gw, tg, clock = rig(max_backoff_sec=0.05)
    server.fail_next["getUpdates"] = [(502, "Bad Gateway", None)] * 15
    tg.start(gw)
    assert wait_for(lambda: tg.status == "error")  # 다시 시도하는 동안은 오류로 보인다
    assert wait_for(lambda: len(server.rejected) >= 15 and tg.status == "connected")
    server.push_message(USER, "다시 연결됨", date=clock.time() + 1)
    assert wait_for(lambda: gw.queue.running is not None)
    assert gw.queue.running.text == "다시 연결됨"
    assert tg._thread is not None and tg._thread.is_alive()


@pytest.mark.parametrize("code", [401, 403])
def test_polling_stops_only_when_the_token_is_rejected(rig, server, code):
    gw, tg, _ = rig(max_backoff_sec=0.05)
    server.fail_next["getUpdates"] = [(code, "Unauthorized", None)]
    tg.start(gw)
    assert wait_for(lambda: tg.status == "token_invalid")
    tg._thread.join(timeout=2.0)
    assert not tg._thread.is_alive()


def test_poll_backoff_is_capped():
    """다시 시도 간격은 점점 길어지되 상한(기본 60초)을 넘지 않는다."""
    tg = TelegramAdapter(BotApi(FAKE_TOKEN, base_url="http://127.0.0.1:9"))
    waits = [tg.poll_backoff(n) for n in range(1, 30)]
    assert waits[0] == 2.0 and waits == sorted(waits) and max(waits) == 60.0


def test_history_command_is_refused_on_telegram_with_a_pointer_to_the_web_screen(rig, server):
    """대화 기록은 채팅 앱에 남지 않게 한다(Rev 2.12): 처리기가 없어도, 기록 내용 없이 웹 화면 안내만 돌려준다."""
    from ohbuba.history import REMOTE_REFUSAL

    gw, tg, clock = rig()
    server.push_message(USER, "/기록", date=clock.time())
    server.push_message(USER, "/기록 검색 비밀번호", date=clock.time())
    tg.poll_once()
    assert server.texts(USER)[-2:] == [REMOTE_REFUSAL, REMOTE_REFUSAL] and "웹 화면" in REMOTE_REFUSAL
    assert gw.queue.running is None  # 큐에 들어가지도 않는다


def test_status_line_with_calls_time_and_cost_is_not_sent_to_telegram(rig, server):
    """Rev 2.13: 대화창에 호출 수·시간·금액 줄을 붙이지 않는다(상세는 /상태)."""
    gw, tg, clock = rig()
    server.push_message(USER, "안녕", date=clock.time())
    tg.poll_once()
    gw.run_pending(lambda t: gw.deliver(Response("answer", "반가워요", "── 호출 2회 · 3.1초 · 오늘 환산 $0.12 / 상한 $30.00")))
    assert server.texts(USER) == ["반가워요"]
