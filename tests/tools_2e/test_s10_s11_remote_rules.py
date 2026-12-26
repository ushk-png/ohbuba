"""S10: 예약은 지정한 도구 중 schedule_ok인 것만, Telegram은 remote_ok이고 실효 위험이 중위험 이하인 것만 쓴다
(skills.tools_schedule_any·tools_remote_any를 끈 경우. 기본값은 사용자 결정으로 켜짐: test_decision_4_free_use.py).
Telegram에서는 도구 만들기·승인을 할 수 없다(S3에서도 확인).
S11: 고위험 도구 카드에는 규칙 버튼이 없다. 중위험 규칙은 정확히 같은 인자에만 맞고, 도구 버전(해시)이 바뀌면 맞지 않는다.
작업 범위(프리셋)는 사용자 도구에 적용하지 않는다."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from tools2e_helpers import (  # noqa: I001
    Rig2C,
    call_cards,
    install,
    spec,
    store_now,
    text_response,
    tool_files,
    tool_texts,
    tools_config,
    use,
)

from ohbuba.commands import handle_command
from ohbuba.schedule.present import render_card
from ohbuba.schedule.store import Schedule
from test_2b2_unattended import run_once, schedule_cfg, tool_names

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

DELETE_PARAM = {"out": {"type": "string", "kind": "path", "access": "delete", "description": "파일"}}


def model_texts(model):
    return [str(m["content"]) for m in model.requests[-1].messages if m.get("role") == "tool"]


# ------------------------------------------------------------------ S10 예약
def test_s10_a_schedule_lists_only_named_schedule_ok_tools_and_logs_the_rest(tmp_path):
    cfg = tools_config(tools_schedule_any=False)  # 선언을 따르게 끈 경우(기본은 지정한 도구 모두: 사용자 결정)
    install(spec("sched-yes", schedule_ok=True), read_confirmed=True, config=cfg)  # 읽기 확인함 → 읽기 위험
    install(spec("sched-no"), read_confirmed=True, config=cfg)
    install(spec("not-named", schedule_ok=True), read_confirmed=True, config=cfg)
    steps = [use("sched-yes", {"text": "점검"}), use("sched-no", {"text": "점검"}), text_response("점검 끝")]
    status, record, model, _ = run_once(tmp_path, steps, tools=["sched-yes", "sched-no", "missing-one"],
                                        approval_scope=["read"], config=cfg)
    names = tool_names(model.requests[0])
    assert "user_sched-yes" in names and "user_sched-no" not in names and "user_not-named" not in names
    assert "tool_draft_write" not in names  # 예약 실행에서는 도구를 만들 수 없다
    texts = model_texts(model)
    assert "ARGV=['점검']" in texts[0] and "ARGV" not in texts[1]
    assert record["tools"] == ["sched-yes v1"]
    assert record["tools_skipped"] == ["sched-no(예약 허용 아님)", "missing-one(없음)"]


def test_s10_a_schedule_without_tools_gets_no_user_tools(tmp_path):
    cfg = tools_config()
    install(spec("sched-yes", schedule_ok=True), config=cfg)
    status, record, model, _ = run_once(tmp_path, [use("sched-yes", {"text": "점검"}), text_response("끝")],
                                        approval_scope=["read", "reversible"], config=cfg)
    assert not any(n.startswith("user_") for n in tool_names(model.requests[0]))
    assert "ARGV" not in " ".join(model_texts(model)) and "tools" not in record


def test_s10_a_schedule_refuses_a_tool_outside_its_approval_scope(tmp_path):
    cfg = tools_config()
    install(spec("sched-yes", schedule_ok=True), config=cfg)  # 읽기 확인 없음 → 중위험(되돌릴 수 있는 변경)은 read 범위 밖
    status, record, model, _ = run_once(tmp_path, [use("sched-yes", {"text": "점검"}), text_response("끝")],
                                        tools=["sched-yes"], approval_scope=["read"], config=cfg)
    text = " ".join(model_texts(model))
    assert "승인 범위 밖" in text and "ARGV" not in text


def test_s10_the_schedule_card_names_tools_versions_and_risk(tmp_path):
    cfg = tools_config()
    install(spec("sched-yes", schedule_ok=True), config=cfg)
    now = datetime(2026, 12, 16, tzinfo=UTC)
    base = dict(id="s1", name="점검", schedule={"daily": "09:00"}, prompt="점검", workdir=str(tmp_path))
    with_tool = render_card(Schedule(**base, tools=["sched-yes"]), schedule_cfg(), now)
    without = render_card(Schedule(**base), schedule_cfg(), now)
    assert "도구(이 예약에서만 씀" in with_tool and "sched-yes v1" in with_tool and "도구(" not in without


# ------------------------------------------------------------------ S10 Telegram
def telegram_rig(tmp_path, monkeypatch, steps, cfg):
    r = Rig2C(tmp_path, monkeypatch, steps, mode="medium_up", config=cfg, answers=True)
    r.kernel.turn_origin = ("telegram", "1")
    return r


def test_s10_telegram_runs_only_remote_ok_tools_at_medium_or_below(tmp_path, monkeypatch):
    cfg = tools_config(tools_remote_any=False)  # 선언을 따르게 끈 경우(기본은 모든 도구: 사용자 결정)
    install(spec("tg-yes", remote_ok=True), config=cfg)
    install(spec("tg-no"), config=cfg)
    install(spec("tg-del", script="write.py", risk="medium", params=DELETE_PARAM, remote_ok=True), config=cfg)
    steps = [use("tg-yes", {"text": "안녕"}), use("tg-no", {"text": "안녕"}), use("tg-del", {"out": "a.txt"}),
             text_response("끝")]
    r = telegram_rig(tmp_path, monkeypatch, steps, cfg)
    r.say("tg-yes, tg-no, tg-del 도구로 a.txt 를 처리해 줘")
    texts = tool_texts(r)
    assert "ARGV=['안녕']" in texts[0]
    assert "원격에서 쓸 수 없음" in texts[1] and "ARGV" not in texts[1]
    assert "원격에서 쓸 수 없음" in texts[2]  # remote_ok여도 실효 위험이 고위험이면 거부
    assert (r.work / "a.txt").read_text(encoding="utf-8") == "x\n"
    assert call_cards(r) == []  # 카드 없이 코드가 거부한다


def test_s10_telegram_tool_command_shows_names_only_and_refuses_changes(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("tg-yes", remote_ok=True, description="설명표식-t9"), config=cfg)
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], config=cfg, answers=True)
    out = handle_command("/도구", r.kernel, r.rig.observer, channel="telegram", user="1")
    assert "tg-yes" in out and "설명표식-t9" not in out
    for words in ("/도구 켜기 tg-yes", "/도구 끄기 tg-yes", "/도구 삭제 tg-yes 확인", "/도구 보기 tg-yes",
                  "/도구 되돌리기 tg-yes"):
        got = handle_command(words, r.kernel, r.rig.observer, channel="telegram", user="1")
        assert "이 컴퓨터" in got, (words, got)
    lan = handle_command("/도구 만들기 글자 출력", r.kernel, r.rig.observer, channel="web", user="web-remote")
    assert "이 컴퓨터" in lan
    assert store_now(cfg).entry("tg-yes")["enabled"] is True and r.rig.model.requests == []


# ------------------------------------------------------------------ S11
def rule_taker(box, scope="folder"):
    def take(card_id):
        r = box[0]
        return {"remember": scope} if r.cards and scope in r.cards[-1].remember_scopes else None
    return take


def rules_rig(tmp_path, monkeypatch, steps, cfg, **kw):
    box: list = []
    r = Rig2C(tmp_path, monkeypatch, steps, mode="medium_up", config=cfg, take_choice=rule_taker(box), answers=True, **kw)
    box.append(r)
    return r


def test_s11_high_risk_tool_cards_have_no_rule_buttons(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("del-file", script="write.py", risk="medium", params=DELETE_PARAM), config=cfg)
    steps = [use("del-file", {"out": "a.txt"}) for _ in range(4)] + [text_response("끝")]
    r = rules_rig(tmp_path, monkeypatch, steps, cfg)
    r.say("정리해줘")
    cards = call_cards(r)
    assert len(cards) == 4 and all(not c.can_remember and not c.remember_scopes for c in cards)
    assert not [x for x in r.kernel._rules.all() if x.tool == "user_del-file"]


@pytest.mark.usefixtures("confirm_medium")
def test_s11_a_medium_rule_matches_only_the_exactly_same_arguments(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("echo-words"), config=cfg)
    same = {"text": "안녕"}
    steps = [use("echo-words", same) for _ in range(5)] + [use("echo-words", {"text": "잘가"}), text_response("끝")]
    r = rules_rig(tmp_path, monkeypatch, steps, cfg)
    r.say("인사말을 여러 번 출력해 줘")
    cards = call_cards(r)
    assert len(cards) == 4 + 1  # 세 번 허용 뒤 넷째 카드에 규칙 버튼 → 같은 인자 다섯째는 카드 없음, 다른 인자는 다시 카드
    assert ["folder" in c.remember_scopes for c in cards] == [False, False, False, True, False]
    assert cards[0].remember_scopes == ("session",)  # 같은 인자 규칙은 첫 카드부터 "이번 세션 허용"만 보인다
    assert "잘가" in cards[-1].command_text
    rules = [x for x in r.kernel._rules.all() if x.tool == "user_echo-words"]
    assert len(rules) == 1 and rules[0].kind == "exact"
    assert rules[0].match.startswith('{"text": "안녕"}#')
    assert sum("ARGV=" in t for t in tool_texts(r)) == 6


def _exact_rule(r, args_json, hash12, cwd):
    made = r.kernel._rules.add("folder", "user_echo-words", "exact", f"{args_json}#{hash12}", "medium", cwd)
    assert not isinstance(made, str), made


@pytest.mark.usefixtures("confirm_medium")
def test_s11_a_rule_stops_matching_after_the_tool_version_changes(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("echo-words"), config=cfg)
    store = store_now(cfg)
    v1 = store.entry("echo-words")["hash"][:12]
    data = spec("echo-words", timeout_sec=12)  # 새 버전(규칙 정리 훅 없이 승인: 해시가 열쇠에 있어 그래도 맞지 않아야 한다)
    store.approve(store.write_draft(tool_files(data), mode="edit", requested=True).id)
    assert store.entry("echo-words")["version"] == 2
    r = Rig2C(tmp_path, monkeypatch, [use("echo-words", {"text": "안녕"}), text_response("끝")], mode="medium_up",
              config=cfg, answers=True)
    _exact_rule(r, '{"text": "안녕"}', v1, r.ws.as_posix())
    r.say("인사말을 출력해 줘")
    assert len(call_cards(r)) == 1


def test_s11_the_same_rule_with_the_current_hash_does_match(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("echo-words"), config=cfg)
    h = store_now(cfg).entry("echo-words")["hash"][:12]
    r = Rig2C(tmp_path, monkeypatch, [use("echo-words", {"text": "안녕"}), text_response("끝")], mode="medium_up",
              config=cfg, answers=True)
    _exact_rule(r, '{"text": "안녕"}', h, r.ws.as_posix())
    r.say("인사말을 출력해 줘")
    assert call_cards(r) == [] and "ARGV=['안녕']" in tool_texts(r)[0]


@pytest.mark.usefixtures("confirm_medium")
def test_s11_scope_presets_do_not_apply_to_user_tools(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("echo-words"), config=cfg)
    for preset in ("edit", "edit_test"):
        r = Rig2C(tmp_path, monkeypatch, [use("echo-words", {"text": "안녕"}), text_response("끝")], mode="medium_up",
                  config=cfg, answers=True)
        r.approver.scope_preset = preset
        r.say("인사말을 출력해 줘")
        assert len(call_cards(r)) == 1, preset
