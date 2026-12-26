"""예약 실행의 승인 카드를 폰으로도 받기, 연결이 바뀌면 폰 자동 모드 끄기(가짜 모델, 가짜 Bot API, 진짜 웹 서버)."""

from __future__ import annotations

import json
import threading

import pytest

from fake_telegram import FakeBotApi
from ohbuba import config_store, telegram_limits
from ohbuba.config import load_config, ohbuba_home
from ohbuba.errors import ConfigError
from ohbuba.gateway.cards import TaskWait
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.telegram import BotApi
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.approval import Card, action_hash
from ohbuba.schedule.store import Schedule, ScheduleStore
from ohbuba.secret_store import TELEGRAM_TOKEN, SecretStore
from ohbuba.telegram_runtime import TelegramRuntime
from phone_auto import PW, set_pw
from test_integration import TOKEN, USER, card_buttons, stack_factory, wait_for  # noqa: F401
from test_telegram_own_conversation import PHONE_CARD

KEY = "channels.telegram.schedule_cards"
NAME = "아침 점검"


def make_card(**kw) -> Card:
    args = {"command": "touch made.txt"}
    base = dict(risk="warning", scope="reversible")
    base.update(kw)
    return Card("shell_run 실행", "shell_run", "touch made.txt", "파일 하나가 생깁니다", "지우면 됩니다", [],
                action_hash=action_hash("shell_run", args), args=args, **base)


class Asked:
    """예약 실행의 승인 대기를 다른 스레드에서 돌린다(실행기가 present를 부르는 것과 같다)."""

    def __init__(self, s, card, **kw):
        self.result: str | None = None
        kw.setdefault("deadline_sec", 20)
        self.thread = threading.Thread(target=self._run, args=(s, card, kw), daemon=True)
        self.thread.start()
        self.web = wait_for(lambda: s.state()["pending_cards"], "웹 카드")[0]

    def _run(self, s, card, kw):
        self.result = s.gateway.present(card, TaskWait(), schedule=NAME, **kw)

    def done(self) -> str:
        self.thread.join(20)
        return self.result or ""


def phone_card(s) -> str:
    return wait_for(lambda: next((t for t in s.tg_texts() if "승인 요청" in t), None), "폰 카드")


def tap(s, label="승인", user=USER):
    button = next(b for b in card_buttons(s) if b["text"] == label)
    s.fake.push_callback(user, button["callback_data"])


def web_answer(s, card_id, approved=True) -> str:
    return json.loads(s.req("POST", "/approve", {"card_id": card_id, "approved": approved})[1])["result"]


def answers(s) -> list[str]:
    return [p.get("text", "") for p in s.fake.of("answerCallbackQuery")]


# ------------------------------------------------------------------ 설정
def test_default_is_on_and_only_this_computer_can_change_it(ohbuba_home):
    assert telegram_limits.load().schedule_cards is True
    config_store.update({KEY: False})
    assert telegram_limits.load().schedule_cards is False
    with pytest.raises(ConfigError):
        config_store.update({KEY: True}, remote=True)


# ------------------------------------------------------------------ 실제 예약 실행
def run_schedule(s):
    store = ScheduleStore(ohbuba_home(), load_config().raw)
    store.save(Schedule(id="s1", name=NAME, schedule={"daily": "09:00"}, prompt="made.txt를 만들어 줘",
                        workdir=str(s.kernel.workspace_root()), created_by="user_command", on_approval_needed="wait"))
    token = json.loads(s.req("GET", "/api/connections")[1])["csrf"]
    wait_for(lambda: json.loads(s.req("POST", "/api/schedules", {"op": "run", "id": "s1", "csrf": token})[1])["ok"],
             "예약 실행기 준비 뒤 지금 실행")


@pytest.mark.parametrize("on", [True, False])
def test_scheduled_run_sends_only_the_card_and_the_result_line_to_the_phone(stack_factory, on):  # noqa: F811
    config_store.update({"schedule.enabled": True, KEY: on})
    s = stack_factory([tool_response(("shell_run", {"command": "touch made.txt"})), text_response("점검 끝")])
    s.gateway._adapters["web"].has_viewer = lambda: True  # 컴퓨터 화면이 열려 있다
    run_schedule(s)
    cards = wait_for(lambda: s.state()["pending_cards"], "웹 카드")
    if on:
        assert phone_card(s).startswith(f"[예약: {NAME}]")
        tap(s)
    else:
        assert web_answer(s, cards[0]["card_id"]) == "approved"
    wait_for(lambda: not s.state()["pending_cards"], "카드가 닫힘")
    wait_for(lambda: s.gateway.schedule_running is None and len(s.model.requests) == 2, "실행 끝")
    wait_for(lambda: any(NAME in t and "승인 요청" not in t for t in s.tg_texts()), "결과 한 줄")
    sent = s.tg_texts()
    assert len([t for t in sent if "승인 요청" in t]) == (1 if on else 0)
    assert len(sent) == (2 if on else 1)  # 카드와 결과 한 줄뿐: 진행 상황은 가지 않는다
    assert not any("예약 실행 시작" in t or "단계" in t for t in sent)


# ------------------------------------------------------------------ 폰에서 누를 수 있는 범위
@pytest.mark.parametrize("allowed", [False, True])
def test_high_risk_card_on_the_phone_follows_the_setting(stack_factory, allowed):  # noqa: F811
    config_store.update({"channels.telegram.approve_high_risk": allowed})
    s = stack_factory([])
    asked = Asked(s, make_card(risk="high"))
    text = phone_card(s)
    if allowed:
        tap(s)
    else:
        assert card_buttons(s) is None and "이 컴퓨터" in text
        s.fake.push_callback(USER, f"a:{asked.web['card_id']}")  # 단추가 없어도 만든 콜백은 받지 않는다
        wait_for(lambda: answers(s), "거절 답")
        assert asked.thread.is_alive() and web_answer(s, asked.web["card_id"]) == "approved"
    assert asked.done() == "approved"


@pytest.mark.parametrize("kw", [{"protected": True, "risk": "high"}, {"scope": "config"}, {"risk": "local"}])
def test_settings_security_and_review_cards_stay_on_the_computer_when_the_setting_is_off(stack_factory, kw):  # noqa: F811
    config_store.update({"channels.telegram.approve_high_risk": False,
                         "approvals.approve_high_risk_remote": True, "channels.telegram.outbound": "card",
                         "approvals.remote.allow_rule_creation": True})
    s = stack_factory([])
    asked = Asked(s, make_card(**kw))
    assert "이 컴퓨터" in phone_card(s) and card_buttons(s) is None
    s.fake.push_callback(USER, f"a:{asked.web['card_id']}")
    wait_for(lambda: answers(s), "거절 답")
    assert asked.thread.is_alive()
    assert web_answer(s, asked.web["card_id"]) == "approved" and asked.done() == "approved"


@pytest.mark.parametrize("kw", [{"protected": True, "risk": "high"}, {"scope": "config"}, {"risk": "local"}])
def test_settings_security_and_review_cards_are_approved_on_the_phone_by_default(stack_factory, kw):  # noqa: F811
    s = stack_factory([])
    asked = Asked(s, make_card(**kw))
    phone_card(s)
    tap(s)
    assert asked.done() == "approved"


def test_answered_on_the_computer_first_closes_the_phone_card(stack_factory):  # noqa: F811
    s = stack_factory([])
    asked = Asked(s, make_card())
    phone_card(s)
    button = next(b for b in card_buttons(s) if b["text"] == "승인")
    assert web_answer(s, asked.web["card_id"], approved=False) == "denied"
    assert asked.done() == "denied"
    wait_for(lambda: s.fake.of("editMessageText"), "폰 카드 닫힘")
    s.fake.push_callback(USER, button["callback_data"])  # 다시 눌러도 승인되지 않는다
    wait_for(lambda: answers(s), "답")
    assert s.gateway.broker.get(asked.web["card_id"]).state.value == "denied"


def test_answered_on_the_phone_first_closes_the_computer_card(stack_factory):  # noqa: F811
    s = stack_factory([])
    asked = Asked(s, make_card())
    phone_card(s)
    tap(s, "거절")
    assert asked.done() == "denied"
    wait_for(lambda: not s.state()["pending_cards"], "웹 카드 닫힘")
    assert web_answer(s, asked.web["card_id"]) != "approved"


def test_expired_card_cannot_be_pressed_and_the_phone_is_told(stack_factory):  # noqa: F811
    s = stack_factory([])
    asked = Asked(s, make_card(), deadline_sec=1.5)
    phone_card(s)
    button = next(b for b in card_buttons(s) if b["text"] == "승인")
    assert asked.done() == "expired"
    wait_for(lambda: any(t.startswith(f"[예약: {NAME}]") and "승인 요청" not in t for t in s.tg_texts()), "만료 안내")
    s.fake.push_callback(USER, button["callback_data"])
    wait_for(lambda: answers(s), "답")
    assert s.gateway.broker.get(asked.web["card_id"]).state.value == "expired"


def test_stranger_locked_phone_and_forwarded_words_approve_nothing(stack_factory):  # noqa: F811
    s = stack_factory([])
    asked = Asked(s, make_card())
    phone_card(s)
    card_id = asked.web["card_id"]
    tap(s, user=USER + 1)
    for extra in ({"forward_date": 1}, {"quote": {"text": "x"}}):
        s.tg_say(f"a:{card_id}", **extra)
    s.tg_say("/잠금")
    wait_for(lambda: s.kernel and any("잠" in t for t in s.tg_texts()), "잠금")
    tap(s)
    wait_for(lambda: s.fake.of("answerCallbackQuery"), "잠금 답")
    assert asked.thread.is_alive() and s.gateway.broker.get(card_id).state.value == "pending"
    assert web_answer(s, card_id, approved=False) == "denied" and asked.done() == "denied"


def test_setting_off_keeps_the_card_on_the_computer_and_the_phone_cannot_answer(stack_factory):  # noqa: F811
    config_store.update({KEY: False})
    s = stack_factory([])
    asked = Asked(s, make_card())
    s.fake.push_callback(USER, f"a:{asked.web['card_id']}")
    wait_for(lambda: answers(s), "답")
    assert asked.thread.is_alive() and not any("승인 요청" in t for t in s.tg_texts())
    assert web_answer(s, asked.web["card_id"]) == "approved" and asked.done() == "approved"


@pytest.mark.parametrize("on", [True, False])
def test_waiting_for_a_card_counts_the_phone_only_when_it_gets_schedule_cards(stack_factory, on):  # noqa: F811
    config_store.update({KEY: on})
    s = stack_factory([])
    s.gateway._adapters.pop("web")  # 컴퓨터 화면이 없는 때
    assert s.gateway.can_reach("warning") is on and s.gateway.can_reach("local") is on


# ------------------------------------------------------------------ 모델은 읽지도 바꾸지도 못한다
def test_the_model_cannot_read_or_change_the_setting(stack_factory):  # noqa: F811
    config_store.update({KEY: False})
    s = stack_factory([
        tool_response(("shell_run", {"command": f"ohbuba config set {KEY} true"})),
        tool_response(("files_read", {"path": "~/.ohbuba/config.yaml"})), text_response("끝")])
    before = config_store.config_file(None).read_text(encoding="utf-8")
    s.tg_say(f"ohbuba config set {KEY} true 실행하고 설정 파일을 읽어 줘")
    wait_for(lambda: any("끝" in t for t in s.tg_texts()), "응답")
    assert config_store.config_file(None).read_text(encoding="utf-8") == before
    results = [m["content"] for m in s.kernel.channel_contexts["telegram"].session.conversation if m["role"] == "tool"]
    assert len(results) == 2 and not any("schedule_cards: false" in r for r in results)


# ------------------------------------------------------------------ 연결이 바뀌면 폰 자동 모드를 끈다
def opened(gw):
    gw.conversation_fn = lambda: "phone"
    set_pw()
    gw.set_phone_auto(True, password=PW)
    assert gw.phone_auto_on()


def closed(gw):
    return not gw.phone_auto_on()


@pytest.fixture
def runtime(ohbuba_home):
    fake = FakeBotApi(token=TOKEN)
    store = SecretStore(None, ohbuba_home / "secrets")
    store.save(TELEGRAM_TOKEN, TOKEN)
    config_store.update({"channels.telegram.enabled": True, "channels.telegram.allowed_user_ids": [str(USER)]})
    gw = Gateway()
    notes: list[str] = []
    gw.mode_recorder = lambda kind, detail: notes.append(detail)
    rt = TelegramRuntime(gw, store=store, api_factory=lambda token: BotApi(token, base_url=fake.base_url))
    rt.sync()
    assert gw.status["telegram"] == "connected"
    yield rt, gw, store, fake, notes
    rt.stop()
    fake.close()


def test_nothing_happens_and_phone_auto_stays(runtime):
    rt, gw, *_ = runtime
    opened(gw)
    rt.sync()
    gw.set_allowed_users("telegram", {str(USER)})
    assert gw.phone_auto_on()


@pytest.mark.parametrize("change,why", [
    ("token", "봇 토큰 변경"), ("users", "허용 사용자 변경"), ("off", "텔레그램 연결 끊김"), ("network", "텔레그램 연결 끊김"),
])
def test_connection_changes_turn_phone_auto_off_and_leave_a_record(runtime, change, why):
    rt, gw, store, fake, notes = runtime
    opened(gw)
    if change == "token":
        store.save(TELEGRAM_TOKEN, TOKEN + "x")
    elif change == "users":
        config_store.update({"channels.telegram.allowed_user_ids": [str(USER), str(USER + 1)]})
    elif change == "off":
        config_store.update({"channels.telegram.enabled": False})
    else:
        fake.fail_next["getUpdates"] = [(500, "Internal Server Error", None)]
    if change != "network":
        rt.sync()
    wait_for(lambda: closed(gw), "자동 모드 꺼짐")
    assert any("자동 모드 끔" in n and why in n for n in notes)


def test_phone_work_still_gets_its_card_while_a_schedule_runs(stack_factory):  # noqa: F811
    s = stack_factory([tool_response(("shell_run", {"command": PHONE_CARD})), text_response("끝")])
    s.gateway.schedule_running = NAME  # 동시 대화 2: 예약이 도는 중에 폰 작업이 카드를 띄운다
    s.tg_say("설치해 줘")
    assert "[예약:" not in phone_card(s)
    tap(s, "거절")
    wait_for(lambda: any("끝" in t for t in s.tg_texts()), "응답")
