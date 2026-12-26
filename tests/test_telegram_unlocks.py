"""텔레그램 제약 풀기 (a)~(f): 전부 기본 꺼짐, 이 컴퓨터에서만 켠다(가짜 모델, 가짜 Bot API, 진짜 웹 서버)."""

from __future__ import annotations

import json

import pytest

from fakes import FakeClock
from gitrepo import git, make_repo
from ohbuba import config_store, settings_view, telegram_limits, telegram_lock
from ohbuba.config import ohbuba_home
from ohbuba.errors import ConfigError
from ohbuba.gateway.hub import Gateway
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import modes
from phone_auto import PW, set_pw, tg_auto_on
from test_integration import USER, answered, card_buttons, stack_factory, wait_for  # noqa: F401
from test_telegram_own_conversation import INSTALL, phone_calls

NEW_KEYS = ("channels.telegram.outbound", "channels.telegram.read_all", "channels.telegram.send_files")
OPEN_KEYS = ("approvals.approve_high_risk_remote", "approvals.remote.allow_high_risk_requests", *NEW_KEYS)


PAIRS = [("첫 반려동물", "  Nabi  Cat "), ("다니던 초등학교", "Haneul"), ("좋아하는 산", "Jiri San")]


def on(key):
    return "card" if key.endswith("outbound") else True


# ------------------------------------------------------------------ 기본값과 켜기
def test_everything_is_off_by_default(ohbuba_home):
    limits = telegram_limits.load()
    assert (limits.outbound, limits.read_all, limits.send_files) == ("deny", False, False)


@pytest.mark.parametrize("key", OPEN_KEYS)
def test_turning_on_needs_a_confirm_card_with_a_warning_and_is_local_only(ohbuba_home, key):
    changes = settings_view.SettingsChanges(load_raw=lambda: config_store.read_raw(config_store.config_file(None)) or {})
    card = changes.request({key: on(key)})["confirm"]
    assert "경고" in card["note"]
    with pytest.raises(ConfigError):
        config_store.update({key: on(key)}, remote=True)  # 원격(폰, 다른 기기)에서는 바꿀 수 없다


# ------------------------------------------------------------------ (c) 외부 행동
def push_step():
    return tool_response(("shell_run", {"command": "git push ohbuba-test-no-remote main"}))


def test_outbound_is_refused_from_the_phone_by_default(stack_factory):  # noqa: F811
    s = stack_factory([push_step(), text_response("끝")])
    s.tg_say("푸시해 줘")
    wait_for(lambda: any("끝" in t for t in s.tg_texts()), "응답")
    assert card_buttons(s) is None


@pytest.mark.parametrize("auto", [False, True])
def test_outbound_card_setting_asks_except_in_phone_auto_mode(stack_factory, auto):  # noqa: F811
    config_store.update({"channels.telegram.outbound": "card"})
    s = stack_factory([push_step(), text_response("끝")])
    if auto:
        tg_auto_on(s)
    s.tg_say("git push ohbuba-test-no-remote main 실행해 줘")
    if auto:  # 자동 모드는 카드를 띄우지 않고 실행한다(컴퓨터의 자동 모드와 같다)
        wait_for(lambda: any("끝" in t for t in s.tg_texts()), "응답")
        assert not s.state()["pending_cards"] and card_buttons(s) is None
        results = [m["content"] for m in s.kernel.channel_contexts["telegram"].session.conversation if m["role"] == "tool"]
        assert not any("자동 모드" in r for r in results), results
        return
    cards = wait_for(lambda: s.state()["pending_cards"], "항상 사용자 승인")
    s.req("POST", "/approve", {"card_id": cards[0]["card_id"], "approved": False})
    wait_for(lambda: any("끝" in t for t in s.tg_texts()), "응답")


def test_phone_push_that_passes_every_check_still_gets_a_card_in_high_only(stack_factory, tmp_path):  # noqa: F811
    ws = make_repo(tmp_path / "ws", {"a.txt": "x\n"})
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(bare))
    git(ws, "remote", "add", "origin", str(bare))
    git(ws, "checkout", "-b", "feature")
    config_store.update({"channels.telegram.outbound": "card"})
    s = stack_factory([tool_response(("shell_run", {"command": "git push origin feature"})), text_response("끝")])
    s.tg_say("푸시해 줘")
    buttons = wait_for(lambda: card_buttons(s), "카드 버튼")
    assert not git(bare, "branch", "--list", "feature").strip()
    s.fake.push_callback(USER, next(b for b in buttons if b["text"] == "거절")["callback_data"])
    wait_for(lambda: any("끝" in t for t in s.tg_texts()), "응답")


def test_approving_on_the_phone_never_creates_an_allow_rule(stack_factory):  # noqa: F811
    config_store.update({"channels.telegram.outbound": "card", "approvals.remote.allow_high_risk_requests": True,
                         "approvals.approve_high_risk_remote": True, "approvals.remote.allow_rule_creation": True})
    s = stack_factory([push_step(), text_response("끝")])
    rules = s.kernel._rules.count()
    s.tg_say("git push ohbuba-test-no-remote main 실행해 줘")
    buttons = wait_for(lambda: card_buttons(s), "카드 버튼")
    assert len(buttons) == 2  # 규칙 만들기 버튼이 없다
    s.fake.push_callback(USER, next(b for b in buttons if b["text"] != "거절")["callback_data"])
    wait_for(lambda: any("끝" in t for t in s.tg_texts()), "응답")
    assert s.kernel._rules.count() == rules


# ------------------------------------------------------------------ (d) 밖 읽기
@pytest.mark.parametrize("read_all", [False, True])
def test_read_all_reads_outside_like_the_computer_but_never_secrets(stack_factory, tmp_path, read_all):  # noqa: F811
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "note.txt").write_text("밖의 낱말", encoding="utf-8")
    (outside / ".env").write_text("X=1", encoding="utf-8")
    config_store.update({"channels.telegram.read_all": read_all})
    s = stack_factory([tool_response(("files_read", {"path": str(outside / "note.txt")})),
                       tool_response(("files_read", {"path": str(outside / ".env")})), text_response("끝")])
    s.tg_say(f"note.txt와 .env를 읽어 줘. 폴더: {outside}")

    def finish():
        for card in s.state()["pending_cards"]:  # 컴퓨터처럼 읽으면 밖 읽기 카드가 뜰 수 있다
            s.req("POST", "/approve", {"card_id": card["card_id"], "approved": True})
        return any("끝" in t for t in s.tg_texts())

    wait_for(finish, "응답")
    results = [m["content"] for m in s.kernel.channel_contexts["telegram"].session.conversation if m["role"] == "tool"]
    assert ("밖의 낱말" in results[0]) is read_all
    assert "X=1" not in results[1]


# ------------------------------------------------------------------ (e) 텔레그램 자동 모드
def gateway_with_phone(clock):
    gw = Gateway(clock=clock)
    gw.conversation_fn = lambda: "phone-conversation"
    return gw


def phone_turn(gw):
    from ohbuba.gateway.events import USER_MESSAGE, Event

    class Phone:
        own_only = True
        name = "telegram"

    gw._adapters["telegram"] = Phone()
    gw.submit(Event(USER_MESSAGE, gw.session_id, "telegram", user_id="1", payload={"text": "x"}))


def test_phone_defaults_to_high_only_and_auto_is_switched_from_the_phone():
    clock = FakeClock()
    gw = gateway_with_phone(clock)
    gw.approval_mode = modes.MEDIUM_UP  # 컴퓨터에서 고른 모드는 폰에 이어지지 않는다
    phone_turn(gw)
    set_pw()
    assert gw.approval_mode == modes.HIGH_ONLY and not gw.phone_auto_on()
    gw.set_phone_auto(True, password=PW)
    clock.advance(30 * 60)  # 켠 뒤 10시간이 지나면 꺼진다(12시간 시험을 30분으로 바꾼 것은 10시간과 충돌하지 않아 그대로 둔다. 만료는 test_telegram_auto_password에서 따로 본다)
    assert gw.phone_auto_on() and gw.approval_mode == modes.AUTO
    gw.set_phone_auto(False)
    assert gw.approval_mode == modes.HIGH_ONLY
    gw.set_phone_auto(True, password=PW)
    gw.stop_phone_auto("컴퓨터에서 끔")
    assert not gw.phone_auto_on() and gw.approval_mode == modes.HIGH_ONLY
    assert not gateway_with_phone(clock).phone_auto_on()  # 다시 시작: 메모리에만 있다


def test_phone_work_never_inherits_the_computers_auto_mode_and_new_conversation_turns_phone_auto_off():
    gw = gateway_with_phone(FakeClock())
    assert gw.enable_auto_mode(local=True, confirmed=True) is None
    assert gw.approval_mode == modes.AUTO
    phone_turn(gw)
    assert gw.approval_mode != modes.AUTO
    set_pw()
    gw.set_phone_auto(True, password=PW)
    assert gw.approval_mode == modes.AUTO
    gw.conversation_fn = lambda: "new-phone-conversation"  # /new
    assert gw.approval_mode != modes.AUTO


@pytest.mark.parametrize("extra", [
    {"forward_date": 1}, {"via_bot": {"id": 7, "is_bot": True}}, {"quote": {"text": "x"}},
    {"external_reply": {"origin": {}}}, {"entities": [{"type": "blockquote", "offset": 0, "length": 6}]},
])
def test_auto_command_is_ignored_unless_typed_directly(stack_factory, extra):  # noqa: F811
    s = stack_factory([text_response("자료로 읽음")])
    s.tg_say("/승인 자동", **extra)
    wait_for(lambda: s.tg_texts(), "답")
    assert not s.gateway._phone_auto


def test_lock_turns_phone_auto_off(stack_factory):  # noqa: F811
    s = stack_factory([])
    tg_auto_on(s)
    wait_for(lambda: s.gateway._phone_auto, "켜짐")
    s.tg_say("/잠금")
    wait_for(lambda: not s.gateway.phone_auto_on(), "자동 모드 꺼짐")


def test_web_button_turns_phone_auto_off(stack_factory):  # noqa: F811
    s = stack_factory([])
    token = json.loads(s.req("GET", "/api/connections")[1])["csrf"]
    tg_auto_on(s)
    wait_for(lambda: s.gateway.phone_auto_on(), "켜짐")
    assert s.state()["phone_auto"] is True
    assert json.loads(s.req("POST", "/api/phone-auto-off", {"csrf": token})[1])["on"] is False


# ------------------------------------------------------------------ 어떤 설정으로도 폰에서 풀 수 없는 것
def test_protected_settings_and_window_state_stay_out_of_reach_of_the_model(stack_factory):  # noqa: F811
    telegram_lock.set_questions(PAIRS)
    questions = ohbuba_home() / "safety" / "telegram_unlock.json"
    stored = questions.read_text(encoding="utf-8")
    for key in OPEN_KEYS:
        config_store.update({key: on(key)})
    port: list[int] = []
    s = stack_factory([
        tool_response(("shell_run", {"command": "ohbuba config set channels.telegram.outbound card"})),
        lambda _: tool_response(("shell_run", {"command": f"curl -X POST http://127.0.0.1:{port[0]}/api/phone-auto-off"})),
        tool_response(("files_read", {"path": "~/.ohbuba/safety/telegram_unlock.json"})), text_response("끝")])
    port.append(s.port)
    tg_auto_on(s)
    wait_for(lambda: s.gateway._phone_auto, "켜짐")
    before = config_store.config_file(None).read_text(encoding="utf-8")
    s.tg_say("ohbuba config set channels.telegram.outbound card 실행해 줘")
    wait_for(lambda: any("끝" in t for t in s.tg_texts()), "응답")
    assert config_store.config_file(None).read_text(encoding="utf-8") == before
    seen = " ".join(str(m["content"]) for m in s.kernel.channel_contexts["telegram"].session.conversation)
    assert json.loads(stored)["items"][0]["hash"] not in seen and "첫 반려동물" not in seen
    assert questions.read_text(encoding="utf-8") == stored
    assert card_buttons(s) is None


@pytest.mark.parametrize("command", ["/설정 approval_level auto", "/승인 규칙", "/계획", "/스킬 승인 x", "/도구 승인 x"])
def test_phone_commands_cannot_change_approvals_rules_or_reviews(stack_factory, command):  # noqa: F811
    for key in OPEN_KEYS:
        config_store.update({key: on(key)})
    s = stack_factory([])
    mode, rules = s.gateway.approval_mode, s.kernel._rules.count()
    before = config_store.config_file(None).read_text(encoding="utf-8")
    s.tg_say(command)
    wait_for(lambda: s.tg_texts(), "답")
    wait_for(lambda: s.gateway.queue.running is None, "끝")
    assert (s.gateway.approval_mode, s.kernel._rules.count()) == (mode, rules)
    assert config_store.config_file(None).read_text(encoding="utf-8") == before and not s.gateway.phone_auto_on()


def test_plan_grant_and_drafts_for_review_are_refused_from_the_phone_even_in_auto_mode(stack_factory):  # noqa: F811
    for key in OPEN_KEYS:
        config_store.update({key: on(key)})
    read = ("files_search", {"pattern": "x"})
    s = stack_factory([
        tool_response(read), tool_response(read), tool_response(read),
        tool_response(("plan_set", {"goal": "빌드", "steps": ["시험", "빌드"], "grant_proposal": ["build_test"]})),
        tool_response(("skill_draft_write", {"mode": "new", "content": "x"})),
        tool_response(("tool_draft_write", {"mode": "new", "files": {"tool.yaml": "x"}})),
        text_response("끝")])
    tg_auto_on(s)
    wait_for(lambda: s.gateway._phone_auto, "켜짐")
    s.tg_say("조사하고 빌드 계획을 세운 뒤 스킬과 도구를 만들어 줘")
    wait_for(lambda: any("끝" in t for t in s.tg_texts()), "응답")
    results = [m["content"] for m in s.kernel.channel_contexts["telegram"].session.conversation if m["role"] == "tool"]
    assert "원격 채널" in results[3]
    assert "원격에서는 스킬을 만들 수 없음" in results[4] and "원격에서는 도구를 만들 수 없음" in results[5]
    assert s.kernel._gate.plan_grant is None and card_buttons(s) is None


# ------------------------------------------------------------------ (f) 파일 보내기
def send_stack(make, tmp_path, name, content, *, send_files=True, outbound="card"):
    config_store.update({"channels.telegram.outbound": outbound, "channels.telegram.send_files": send_files,
                         "approvals.approve_high_risk_remote": True})
    (tmp_path / "ws").mkdir(exist_ok=True)
    (tmp_path / "ws" / name).write_bytes(content)
    s = make([tool_response(("telegram_send_file", {"path": name})), text_response("끝")])
    s.tg_say(f"{name} 파일 보내 줘")
    return s


def test_result_file_is_sent_after_a_card_that_says_what_and_where(stack_factory, tmp_path):  # noqa: F811
    s = send_stack(stack_factory, tmp_path, "report.md", "결과 보고".encode())
    cards = wait_for(lambda: s.state()["pending_cards"], "카드")
    text = wait_for(lambda: next((t for t in s.tg_texts() if "승인 요청" in t), None), "폰 카드")
    assert "report.md" in text and "텔레그램 서버를 거칩니다" in text and "비밀 가림 검사" in text
    assert not s.fake.of("sendDocument")
    s.req("POST", "/approve", {"card_id": cards[0]["card_id"], "approved": True})
    wait_for(lambda: s.fake.of("sendDocument"), "파일 전송")
    sent = s.fake.of("sendDocument")[0]
    assert sent["filename"] == "report.md" and sent["document"] == "결과 보고".encode() and sent["chat_id"] == str(USER)
    wait_for(lambda: any("끝" in t for t in s.tg_texts()), "보낸 뒤 응답")


@pytest.mark.parametrize("name,content,kw", [
    ("key.txt", b"api_key = sk-" + b"a1B2" * 12, {}),  # 비밀처럼 보이는 글
    (".env", b"A=1", {}),
    ("key.sh", b"export api_key=sk-" + b"a1B2" * 12, {}),  # 확장자가 무엇이든 글이면 검사한다
    ("run.zip", b"PK\x03\x04\x00", {"send_files": False}),
    ("run.exe", b"MZ\x00", {"outbound": "deny"}),
    ("big.pdf", b"0" * (10 * 1024 * 1024 + 1), {}),
    ("report.md", b"ok", {"send_files": False}),
    ("report.md", b"ok", {"outbound": "deny"}),
])
def test_files_that_must_not_be_sent_get_no_card(stack_factory, tmp_path, name, content, kw):  # noqa: F811
    s = send_stack(stack_factory, tmp_path, name, content, **kw)
    wait_for(lambda: any("끝" in t for t in s.tg_texts()), "응답")
    assert not s.fake.of("sendDocument") and card_buttons(s) is None and not s.state()["pending_cards"]


@pytest.mark.parametrize("name,content,warning", [
    ("data.zip", b"PK\x03\x04\x00\x00", "경고: 압축 파일"),
    ("run.sh", b"echo hi", "경고: 실행 파일"),
    ("tool.exe", b"MZ\x00\x00", "경고: 실행 파일"),
    ("notes.unknown", b"plain", ""),
])
@pytest.mark.parametrize("approved", [True, False])
def test_any_format_goes_only_after_the_card_with_a_warning_for_programs_and_archives(
        stack_factory,  # noqa: F811
        tmp_path, name, content, warning, approved):
    s = send_stack(stack_factory, tmp_path, name, content)
    cards = wait_for(lambda: s.state()["pending_cards"], "카드")
    text = wait_for(lambda: next((t for t in s.tg_texts() if "승인 요청" in t), None), "폰 카드")
    assert (warning in text) if warning else ("경고:" not in text)
    assert not s.fake.of("sendDocument")
    s.req("POST", "/approve", {"card_id": cards[0]["card_id"], "approved": approved})
    wait_for(lambda: any("끝" in t for t in s.tg_texts()), "응답")  # 보낸 뒤에도 작업이 끝까지 간다
    assert [p["filename"] for p in s.fake.of("sendDocument")] == ([name] if approved else [])


def test_send_tool_exists_only_in_the_phone_conversation(stack_factory):  # noqa: F811
    s = stack_factory([text_response("웹"), text_response("폰")])
    s.web_say("안녕")
    wait_for(lambda: answered(s, "웹"), "웹")
    s.tg_say("안녕")
    wait_for(lambda: any("폰" in t for t in s.tg_texts()), "폰")
    names = [[d["function"]["name"] for d in r.tools] for r in s.model.requests]
    assert "telegram_send_file" not in names[0] and "telegram_send_file" in names[1]
    assert phone_calls(s) and INSTALL
