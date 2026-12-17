"""사용자 결정 4(2-E): 도구는 자유롭게 쓴다.

1) 처음부터 켜짐(skills.tools_enabled 기본 true). 2) 예약에 지정한 도구는 schedule_ok가 없어도 쓴다(예약의 승인 범위는 그대로).
3) Telegram·LAN 웹에서도 모든 사용자 도구를 쓰고, 고위험 사용자 도구 카드도 그 채널에서 승인한다. 내장 도구의 원격 규칙과
로컬 전용 카드(스킬·도구 검토)는 그대로다. 4) 켜 둘 수 있는 도구 개수 제한 없음(skills.max_tools 0).
무해한 가짜 프로그램과 가짜 모델만 쓴다.
"""

from __future__ import annotations

from tools2e_helpers import (  # noqa: I001
    Rig2C,
    call_cards,
    install,
    model_tool_names,
    spec,
    store_now,
    text_response,
    tool_texts,
    tools_config,
    use,
    write_config,
)

from ohbuba.config import Config
from ohbuba.config_schema import SETTINGS
from ohbuba.gateway.cards import ApprovalPolicy, CardBroker, Risk
from ohbuba.skills.store import SkillSettings
from test_2b2_unattended import run_once, tool_names

WRITE_PARAM = {"out": {"type": "string", "kind": "path", "access": "delete", "description": "파일"}}


class Clock:
    t = 1000.0

    def time(self):
        return self.t

    def monotonic(self):
        return self.t


def test_d4_defaults_match_the_decision():
    s = SkillSettings.from_raw(Config().raw)
    assert (s.tools_enabled, s.max_tools, s.tools_schedule_any, s.tools_remote_any) == (True, 0, True, True)
    defaults = {x.path: x.default for x in SETTINGS}
    assert defaults["skills.tools_enabled"] is True and defaults["skills.max_tools"] == 0
    assert defaults["skills.tools_schedule_any"] is True and defaults["skills.tools_remote_any"] is True
    off = SkillSettings.from_raw({"skills": {"tools_enabled": False, "max_tools": 20, "tools_schedule_any": False,
                                             "tools_remote_any": False}})
    assert (off.tools_enabled, off.max_tools, off.tools_schedule_any, off.tools_remote_any) == (False, 20, False, False)


def test_d4_1_default_config_lists_user_tools(tmp_path, monkeypatch):
    cfg = write_config({})
    install(spec("echo-words"), read_confirmed=True, config=cfg)
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], config=cfg)
    names = model_tool_names(r)
    assert "user_echo-words" in names and "tool_draft_write" in names


def test_d4_4_no_count_limit_by_default_and_a_set_limit_still_holds(tmp_path):
    cfg = tools_config()
    for i in range(25):
        install(spec(f"many-{i}"), config=cfg)
    assert sum(1 for e in store_now(cfg).entries() if e.get("enabled")) == 25
    capped = tools_config(max_tools=25)
    store = store_now(capped)
    draft = store.write_draft({"tool.yaml": "name: x\n"}, mode="new", requested=True)
    assert any("25개까지" in p for p in store.check(draft)["problems"])


def test_d4_2_schedule_uses_a_named_tool_without_schedule_ok(tmp_path):
    cfg = tools_config()
    install(spec("plain"), read_confirmed=True, config=cfg)  # schedule_ok 없음, 읽기 확인함 → 읽기 위험
    install(spec("not-named"), read_confirmed=True, config=cfg)
    status, record, model, _ = run_once(tmp_path, [use("plain", {"text": "점검"}), text_response("끝")],
                                        tools=["plain"], approval_scope=["read"], config=cfg)
    names = tool_names(model.requests[0])
    assert "user_plain" in names and "user_not-named" not in names  # 지정한 도구만
    text = " ".join(str(m["content"]) for m in model.requests[-1].messages if m.get("role") == "tool")
    assert "ARGV=['점검']" in text and record["tools"] == ["plain v1"]


def test_d4_2_schedule_scope_still_limits_a_tool_without_schedule_ok(tmp_path):
    cfg = tools_config()
    install(spec("plain"), config=cfg)  # 읽기 확인 없음 → 중위험, 예약 범위 read 밖
    status, record, model, _ = run_once(tmp_path, [use("plain", {"text": "점검"}), text_response("끝")],
                                        tools=["plain"], approval_scope=["read"], config=cfg)
    text = " ".join(str(m["content"]) for m in model.requests[-1].messages if m.get("role") == "tool")
    assert "승인 범위 밖" in text and "ARGV" not in text


def telegram_rig(tmp_path, monkeypatch, steps, cfg):
    r = Rig2C(tmp_path, monkeypatch, steps, mode="medium_up", config=cfg, answers=True)
    r.kernel.turn_origin = ("telegram", "1")
    return r


def test_d4_3_telegram_runs_tools_without_remote_ok_and_high_risk_goes_to_a_user_tool_card(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("tg-no"), config=cfg)  # remote_ok 없음
    install(spec("tg-del", script="write.py", risk="medium", params=WRITE_PARAM), config=cfg)  # 실효 고위험
    steps = [use("tg-no", {"text": "안녕"}), use("tg-del", {"out": "a.txt"}), text_response("끝")]
    r = telegram_rig(tmp_path, monkeypatch, steps, cfg)
    r.say("tg-no, tg-del 도구로 a.txt 를 처리해 줘")
    texts = tool_texts(r)
    assert "ARGV=['안녕']" in texts[0]
    cards = call_cards(r)
    assert len(cards) == 1 and cards[0].tool == "user_tg-del" and cards[0].risk == "high" and cards[0].user_tool
    assert cards[0].can_remember is False  # 고위험에는 규칙 버튼이 없다(2-C 그대로)
    assert (r.work / "a.txt").read_text(encoding="utf-8") == "written\n"  # 카드에서 승인한 뒤 실행


def test_d4_3_policy_opens_remote_approval_only_for_user_tool_cards():
    policy = Config().approval_policy()
    assert policy.approve_user_tools_remote is True
    assert policy.decide(Risk.HIGH, "low", user_tool=True)[0] is True
    assert policy.decide(Risk.HIGH, "low")[0] is False  # 내장 도구의 고위험은 여전히 이 컴퓨터에서만
    assert policy.decide(Risk.LOCAL, "low", user_tool=True)[0] is False  # 검토 카드는 어떤 설정으로도 원격 불가
    off = write_config({"skills": {"tools_remote_any": False}}).approval_policy()
    assert off.decide(Risk.HIGH, "low", user_tool=True)[0] is False


def test_d4_3_broker_accepts_a_telegram_approval_for_a_user_tool_card_only():
    broker = CardBroker(ApprovalPolicy(approve_user_tools_remote=True), Clock())
    mine = broker.create("user_tg-del", "h1", Risk.HIGH, ("telegram",), user_tool=True)
    builtin = broker.create("files_delete", "h2", Risk.HIGH, ("telegram",))
    review = broker.create("tool_review", "h3", Risk.LOCAL, ("telegram",), user_tool=True)
    assert broker.respond(mine.card_id, True, channel="telegram", trust="low").result == "approved"
    assert broker.respond(builtin.card_id, True, channel="telegram", trust="low").result == "high_risk_remote"
    assert broker.respond(review.card_id, True, channel="telegram", trust="low").result == "high_risk_remote"


def test_d4_3_switch_off_restores_the_old_telegram_rule(tmp_path, monkeypatch):
    cfg = tools_config(tools_remote_any=False)
    install(spec("tg-no"), config=cfg)
    r = telegram_rig(tmp_path, monkeypatch, [use("tg-no", {"text": "안녕"}), text_response("끝")], cfg)
    r.say("tg-no 도구 써 줘")
    assert "원격에서 쓸 수 없음" in tool_texts(r)[0] and call_cards(r) == []


def test_d4_3_a_user_tool_touching_a_protected_path_keeps_the_local_only_card(tmp_path, monkeypatch):
    from tools2e_helpers import ohbuba_home

    cfg = tools_config()
    install(spec("tg-cfg", script="write.py", risk="medium", params=WRITE_PARAM), config=cfg)
    target = str(ohbuba_home() / "config.yaml")
    r = telegram_rig(tmp_path, monkeypatch, [use("tg-cfg", {"out": target}), text_response("끝")], cfg)
    r.say(f"tg-cfg 도구로 {target} 를 처리해 줘")
    cards = call_cards(r)
    assert cards and cards[0].protected and not cards[0].user_tool  # 보호 항목 카드는 원격 승인을 열지 않는다
