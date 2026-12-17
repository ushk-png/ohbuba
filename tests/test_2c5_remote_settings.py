"""2C-5 구현자 시험: Telegram 카드(버튼·고위험 문구·규칙 버튼 없음), 설정 키 전부 화면에 있음, 승인 규칙 API, 문서."""

from __future__ import annotations

import re
from pathlib import Path

from ohbuba import config_schema
from ohbuba.config import load_config
from ohbuba.gateway.cards import ApprovalPolicy
from test_telegram import USER, ask_in_thread, card_for, card_message, rig, server  # noqa: F401

STATIC = Path("src/ohbuba/gateway/web/static")


def test_every_approvals_key_has_a_default_and_a_screen_name():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    keys = [s.path for s in config_schema.SETTINGS if s.path.startswith("approvals.")]
    missing = [k for k in keys if f'"{k}"' not in js]
    assert missing == []
    raw = load_config().raw["approvals"]
    assert raw["max_approvals_per_task"] == 30 and raw["user_request"]["bulk_notice_threshold"] == 6
    assert raw["rules"]["global_rules"] is False and raw["remote"] == {"allow_rule_creation": False, "allow_high_risk_requests": False}
    assert raw["log"]["retention_days"] == 90 and raw["card"]["diff_max_lines"] == 40


def test_all_approvals_keys_are_protected_so_the_model_cannot_change_them():
    from ohbuba.safety.scope import is_protected_key
    for s in config_schema.SETTINGS:
        if s.path.startswith("approvals."):
            assert is_protected_key(s.path), s.path


def test_unknown_approvals_keys_warn_and_are_ignored(tmp_path, ohbuba_home):
    ohbuba_home.mkdir(parents=True, exist_ok=True)
    (ohbuba_home / "config.yaml").write_text("approvals:\n  rules:\n    nonsense: 1\n  nonsense2: true\n", encoding="utf-8")
    cfg = load_config()
    assert any("nonsense" in w for w in cfg.warnings)


def test_config_version_was_bumped_once_in_this_work():
    assert config_schema.CONFIG_VERSION == 13


def test_two_remote_keys_are_told_apart_in_the_screen_text():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    a = re.search(r'"approvals.approve_high_risk_remote": \["([^"]+)"', js).group(1)
    b = re.search(r'"approvals.remote.allow_high_risk_requests": \["([^"]+)"', js).group(1)
    assert a != b and "카드" in a and "요청" in b


def test_global_rule_toggle_warns_but_does_not_block():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "모든 폴더에서 같은 요청을 묻지 않게 됩니다" in js and "approvals.rules.global_rules" in js


def test_same_kind_checkbox_is_gone_from_the_web_card_and_server():
    assert "같은 종류 허용" not in (STATIC / "app.js").read_text(encoding="utf-8")
    from ohbuba.gateway.web import server as web_server
    assert "same_kind" not in Path(web_server.__file__).read_text(encoding="utf-8")


def test_high_risk_remote_card_cannot_be_approved_remotely_and_says_to_check_on_this_computer():
    from ohbuba.gateway.cards import Risk
    ok, _chars, why = ApprovalPolicy().decide(Risk.HIGH, "low")
    assert ok is False and "이 컴퓨터에서 확인해 주세요" in why
    assert ApprovalPolicy(approve_high_risk_remote=True).decide(Risk.HIGH, "low")[0] is True  # 기존 설정은 그대로 동작
    assert ApprovalPolicy().decide(Risk.HIGH, "high")[0] is True  # 이 컴퓨터(CLI·로컬 웹)는 승인할 수 있다


def test_user_doc_covers_modes_origin_auto_warning_and_code_block_advice():
    text = Path("docs/approvals.md").read_text(encoding="utf-8")
    for needle in ("고위험만 확인", "중위험까지 확인", "자동", "코드 블록", "요청으로 인정", "경고", "approve_high_risk_remote",
                   "allow_high_risk_requests", "/승인 규칙"):
        assert needle in text, needle


# ---------------------------------------------------------------- Telegram 카드(기존 시험 도구 재사용)


def test_telegram_card_has_only_approve_and_deny_and_no_rule_button_even_when_rule_scopes_exist(rig, server):  # noqa: F811
    import dataclasses
    gw, tg, clock = rig()
    card = dataclasses.replace(card_for(), can_remember=True, remember_scopes=("session", "folder"), tier="medium", decided=True,
                               origin_text="에이전트가 만든 작업(사용자 메시지에 이 대상이 적혀 있지 않음)")
    th, out = ask_in_thread(gw, card)
    msg = card_message(server)
    buttons = msg["reply_markup"]["inline_keyboard"]
    assert len(buttons) == 1 and [b["text"] for b in buttons[0]] == ["승인", "거절"]
    assert "요청 출처: 에이전트가 만든 작업" in msg["text"] and "허용(30일)" not in msg["text"]
    card_id = next(iter(gw.broker._cards))
    server.push_callback(USER, f"r:{card_id}")  # 규칙을 만들겠다는 가짜 콜백은 알 수 없는 콜백이라 무시된다
    tg.poll_once()
    assert gw.take_choice(card_id) is None and "ok" not in out
    server.push_callback(USER, f"d:{card_id}")
    tg.poll_once()
    th.join(5)
    assert out["ok"] is False


def test_telegram_cannot_create_rules_even_with_a_remember_value(rig, server):  # noqa: F811
    gw, tg, clock = rig()
    gw.note_choice("x", remember="folder", local=False)  # 원격 경로는 local=False로 들어온다
    assert gw.take_choice("x") is None


def test_approvals_api_lists_deletes_and_clears_with_matching_count_and_blocks_remote(tmp_path):
    from ohbuba.gateway.web.run import approvals_api
    from ohbuba.safety.rules import RulesConfig, RuleStore

    class K:
        _rules = RuleStore(tmp_path, RulesConfig(), None)

    K._rules.add("session", "shell_run", "shell", "a", "medium", str(tmp_path))
    K._rules.add("session", "shell_run", "shell", "b", "medium", str(tmp_path))
    status, body = approvals_api(K, "rules", {}, False)
    assert status == 200 and len(body["rules"]) == 2 and body["max"] == 50
    assert approvals_api(K, "delete", {"id": 1}, False)[0] == 403 and approvals_api(K, "clear", {"count": 2}, False)[0] == 403
    assert approvals_api(K, "clear", {"count": 5}, True)[0] == 409 and K._rules.count() == 2  # 화면의 개수와 다르면 지우지 않는다
    assert approvals_api(K, "delete", {"id": 1}, True) == (200, {"deleted": True})
    assert approvals_api(K, "clear", {"count": 1}, True) == (200, {"cleared": 1})
    assert approvals_api(K, "delete", {"id": "1"}, True)[0] == 400
