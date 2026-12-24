"""2F-51 PR-2: 텔레그램 영어 명령 /new /stop /model /models (가짜 Bot API 서버, 실제 커널, 가짜 모델, 임시 HOME)."""

from __future__ import annotations

import pytest

from fake_telegram import FAKE_TOKEN, FakeBotApi
from fakes import FakeClock, make_rig
from ohbuba.channel_commands import (
    MODEL_BUSY_TEXT,
    MODEL_UNKNOWN_TEXT,
    NEW_BUSY_TEXT,
    NOTHING_TO_STOP_EN,
    register_channel_commands,
)
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.events import USER_MESSAGE, Event
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.telegram import BotApi, Pairing, TelegramAdapter, connect_telegram
from ohbuba.gateway.telegram.adapter import COMMANDS, ENGLISH_COMMANDS, HELP_TEXT
from ohbuba.models.fake import text_response
from ohbuba.models.provider import model_catalog

USER = 4242  # 가짜 사용자 번호
STRANGER = 9999
SECRETS = ("xai-", "sk-", "Bearer", "http://", "https://", "/Users/", "api_key", "token", FAKE_TOKEN)


@pytest.fixture
def env(tmp_path):
    server = FakeBotApi()
    clock = FakeClock()
    kernel_rig = make_rig(tmp_path, [text_response("ok")])
    gw = Gateway(clock=clock, policy=ApprovalPolicy())
    api = BotApi(FAKE_TOKEN, base_url=server.base_url, clock=clock, sleep=clock.advance)
    tg = TelegramAdapter(api, clock=clock, allowed_user_ids=(USER,), poll_timeout=0, typing_every_sec=60,
                         download_dir=tmp_path / "dl", pairing=Pairing(clock))
    connect_telegram(gw, tg)
    register_channel_commands(gw, kernel_rig.kernel)
    tg.bind(gw)
    tg.prepare()
    gw.started_at = clock.time()

    class Env:
        pass

    e = Env()
    e.server, e.gw, e.tg, e.kernel, e.rig, e.clock = server, gw, tg, kernel_rig.kernel, kernel_rig, clock
    e.say = lambda text, uid=USER, **extra: tg.handle_update({"update_id": 1, "message": {
        "message_id": 1, "date": 0, "from": {"id": uid, "is_bot": False}, "chat": {"id": uid, "type": "private"},
        "text": text, **extra}})
    e.last = lambda: server.texts(USER)[-1]
    yield e
    tg.stop()
    server.close()


@pytest.fixture
def two_models(monkeypatch):
    """지금 선언된 모델이 하나뿐이라, 시험에서만 두 번째 모델 선언을 더한다(공급자 선언은 그대로)."""
    import dataclasses

    from ohbuba.models import provider as prov

    real = prov.model_catalog

    def catalog(name):
        base = real(name)
        return [*base, dataclasses.replace(base[0], name="grok-test-2")] if base else base

    monkeypatch.setattr(prov, "model_catalog", catalog)


def catalog_names(env):
    from ohbuba.models import provider

    return [m.name for m in provider.model_catalog(env.kernel._config.provider)]


def busy(env):
    env.gw.submit(Event(USER_MESSAGE, env.gw.session_id, "telegram", user_id=str(USER), payload={"text": "긴 작업"}))
    assert env.gw.queue.running is not None


# ------------------------------------------------------------------ /new
def test_new_starts_a_new_conversation_the_same_way_as_the_korean_command(env):
    before = env.kernel._session.conversation_id
    env.kernel._session.requirements = ()
    assert env.say("/new") == "command"
    assert env.gw.queue.running.text == "/정리" and env.gw.queue.running.channel == "telegram"  # /정리와 같은 경로
    from ohbuba.commands import handle_command

    out = handle_command("/정리", env.kernel, env.rig.observer, "telegram")  # 작업 스레드가 할 일
    assert "새 대화" in out and env.kernel._session.conversation_id != before


def test_new_while_running_does_not_queue_and_points_to_stop(env):
    busy(env)
    waiting = len(env.gw.queue._waiting)
    env.say("/new")
    assert env.last() == NEW_BUSY_TEXT and "/stop" in NEW_BUSY_TEXT
    assert len(env.gw.queue._waiting) == waiting  # 대기열에도 넣지 않는다


def test_new_twice_in_a_row_makes_two_distinct_conversations(env):
    from ohbuba.commands import handle_command

    seen = [env.kernel._session.conversation_id]
    for _ in range(2):
        handle_command("/정리", env.kernel, env.rig.observer, "telegram")
        seen.append(env.kernel._session.conversation_id)
    assert len(set(seen)) == 3


def test_web_gets_a_line_that_the_conversation_started_from_telegram(env):
    from ohbuba.commands import handle_command

    notes = []
    env.kernel.conversation_listeners.append(lambda cid, reason: notes.append(env.kernel.conversation_origin))
    handle_command("/정리", env.kernel, env.rig.observer, "telegram")
    handle_command("/정리", env.kernel, env.rig.observer, "web")
    assert notes == ["telegram", "web"] and env.kernel.conversation_origin is None


def test_web_screen_line_names_telegram(tmp_path):
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "src/ohbuba/gateway/web/run.py").read_text(encoding="utf-8")
    assert "텔레그램에서 새 대화를 시작함" in src and 'kernel.conversation_origin == "telegram"' in src


# ------------------------------------------------------------------ /stop
def test_stop_when_idle_says_nothing_to_stop(env):
    env.say("/stop")
    assert env.last() == NOTHING_TO_STOP_EN and not env.gw.stop_requested


def test_stop_while_running_uses_the_same_stop_as_the_korean_command(env):
    busy(env)
    env.say("/stop")
    assert env.gw.stop_requested is True and "중지를 요청했습니다" in env.last()
    env.gw.stop_requested = False
    env.say("/중지")  # 한글 명령도 같은 결과(회귀)
    assert env.gw.stop_requested is True and "중지를 요청했습니다" in env.last()


def test_stop_drops_waiting_messages_like_the_web_stop(env):
    busy(env)
    assert env.gw.submit(Event(USER_MESSAGE, env.gw.session_id, "telegram", user_id=str(USER), payload={"text": "대기"})) == "queued"
    env.say("/stop")
    assert not env.gw.queue._waiting  # 기존 중지 동작(대기 메시지 취소)을 그대로 따른다


# ------------------------------------------------------------------ /models, /model
def test_models_lists_names_and_current_model_without_secrets(env):
    env.say("/models")
    text = env.last()
    names = [m.name for m in model_catalog(env.kernel._config.provider)]
    assert env.kernel.model_name in text and all(n in text for n in names)
    assert not any(s in text for s in SECRETS)


def test_models_output_is_redacted_even_with_a_secret_in_the_model_name(env, monkeypatch):
    from ohbuba.models import provider as prov

    key = "xai-" + "Qw3Er4Ty" * 5
    spec = model_catalog(env.kernel._config.provider)[0]
    monkeypatch.setattr(prov, "model_catalog", lambda p: [type(spec)(**{**spec.__dict__, "name": key})] if hasattr(spec, "__dict__") else [spec])
    env.say("/models")
    assert key not in " ".join(env.server.texts(USER))  # 보내기 길(비밀 가리기)을 거친다


def test_model_without_argument_shows_current_model(env):
    env.say("/model")
    assert env.kernel.model_name in env.last()


def test_model_changes_to_a_listed_name_and_audits_it(env, two_models):
    names = catalog_names(env)
    target = next(n for n in names if n != env.kernel.model_name)
    old = env.kernel.model_name
    env.say(f"/model {target}")
    assert env.kernel.model_name == target and target in env.last()
    rows = env.rig.audit.rows("model_change")
    assert rows and old in rows[-1]["detail"] and target in rows[-1]["detail"] and rows[-1]["tool"] == "telegram"


def test_model_rejects_unknown_name_and_changes_nothing(env):
    old = env.kernel.model_name
    for bad in ("없는모델", "../../etc/passwd", "x" * 300, "xai-" + "a" * 40):
        env.say(f"/model {bad}")
        assert env.last() == MODEL_UNKNOWN_TEXT and env.kernel.model_name == old


def test_model_while_running_does_not_change(env, two_models):
    names = catalog_names(env)
    target = next(n for n in names if n != env.kernel.model_name)
    old = env.kernel.model_name
    busy(env)
    env.say(f"/model {target}")
    assert env.last() == MODEL_BUSY_TEXT and env.kernel.model_name == old and env.kernel.pending_model is None


def test_model_change_does_not_touch_protected_settings(env, two_models):
    import copy

    names = catalog_names(env)
    target = next(n for n in names if n != env.kernel.model_name)
    raw = copy.deepcopy(env.kernel.config.raw)
    env.say(f"/model {target}")
    assert env.kernel.config.raw == raw  # 설정(예산·승인·보호 항목)은 그대로: 지금 대화의 모델만 바뀐다


# ------------------------------------------------------------------ 누가 보낸 명령인가
@pytest.mark.parametrize("cmd", ["/new", "/stop", "/models", "/model", "/model x"])
def test_commands_from_unlisted_chats_are_ignored(env, cmd):
    before = len(env.server.texts())
    assert env.say(cmd, uid=STRANGER) == "ignored"
    assert len(env.server.texts()) == before and env.gw.queue.running is None


def test_group_chat_commands_are_ignored(env):
    r = env.tg.handle_update({"update_id": 2, "message": {"message_id": 2, "date": 0, "from": {"id": USER, "is_bot": False},
                                                         "chat": {"id": -100, "type": "group"}, "text": "/new"}})
    assert r == "ignored" and env.gw.queue.running is None


@pytest.mark.parametrize("extra", [{"forward_origin": {"type": "user"}}, {"via_bot": {"id": 1}}])
def test_forwarded_or_via_bot_text_is_not_a_command(env, extra):
    env.say("/new", **extra)
    assert env.gw.queue.running is None or env.gw.queue.running.text != "/정리"
    env.say("/stop", **extra)
    assert env.gw.stop_requested is False


def test_model_output_that_looks_like_a_command_never_runs(env):
    """모델이 쓴 글·외부 글은 명령 경로(허용된 사용자가 직접 보낸 텔레그램 메시지)로 들어가지 않는다."""
    env.kernel._session.conversation.append({"role": "assistant", "content": "/new\n/stop\n/model 아무거나"})
    env.gw.deliver(__import__("ohbuba.kernel.exit", fromlist=["Response"]).Response(text="/new /stop /model x", status="", outcome="done"))
    assert env.gw.queue.running is None and env.gw.stop_requested is False


# ------------------------------------------------------------------ 도움말과 회귀
def test_help_lists_the_four_new_commands_in_plain_words(env):
    for name in ENGLISH_COMMANDS:
        line = next(line for line in HELP_TEXT.splitlines() if line.startswith(f"/{name}:"))
        assert len(line) > len(name) + 8
        assert name in COMMANDS
    env.say("/도움말")
    assert all(f"/{n}" in env.last() for n in ENGLISH_COMMANDS)


def test_korean_commands_still_work(env):
    env.say("/상태")
    assert env.server.texts(USER)
    env.say("/정리")
    assert env.gw.queue.running is not None and env.gw.queue.running.text == "/정리"
    env.say("/중지")
    assert env.gw.stop_requested is True


def test_uppercase_english_command_is_accepted_and_unknown_one_gets_the_usage_list(env):
    env.say("/NEW")
    assert env.gw.queue.running is not None
    env.say("/nothing")
    assert "알 수 없는 명령" in env.last() and "/new" in env.last()


def test_no_command_menu_registration_call_exists_in_product_code():
    """명령 메뉴를 텔레그램에 등록하는 외부 호출(setMyCommands)은 이 저장소에 없고 이번에도 만들지 않았다."""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src"
    assert not [p for p in src.rglob("*.py") if "setMyCommands" in p.read_text(encoding="utf-8")]
