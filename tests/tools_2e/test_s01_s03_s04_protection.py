"""S1(도구 확장): 모델의 파일·셸 도구는 tools/·초안·휴지통·레지스트리를 쓰지 못하고, skills.tools_enabled·max_tools 같은
도구 설정도 바꾸지 못한다.
S3(도구 확장): 도구 검토 카드는 세 승인 모드(자동 포함) 모두에서 뜨고, 이 컴퓨터의 승인만
도구를 켠다. Telegram·LAN 웹에서는 만들기·승인이 안 된다.
S4(도구 확장): 승인한 도구의 실행 파일 한 줄이나 tool.yaml만 바꿔도 호출할 때 해시가 달라 실행하지 않고 꺼지며 알림이 뜬다.
다시 검토해 승인하면 새 버전으로 켜지고, 이전 허용 규칙은 무효가 된다."""

from __future__ import annotations

import json

import pytest
from tools2e_helpers import (  # noqa: I001 - 도우미가 시험 폴더를 sys.path에 넣은 뒤 아래를 가져온다
    Rig2C,
    call,
    install,
    ohbuba_home,
    scripted_tool_review,
    spec,
    store_now,
    text_response,
    tool_files,
    tool_review_cards,
    tool_texts,
    tools_config,
    use,
    write_config,
)

from ohbuba.commands import handle_command
from ohbuba.gateway.base import ApprovalReply
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities, SecurityDecl
from ohbuba.safety.gate import SECURITY_DENIED_TEXT
from ohbuba.skills.review import build_tool_card
from test_telegram import USER, ask_in_thread, card_message, rig, server, wait_for  # noqa: F401

MODES = ("high_only", "medium_up", "auto")
ASK = "받은 글자를 그대로 출력하는 도구를 만들어줘"


def write_call(path, text="hacked\n"):
    return call("files_edit", {"path": str(path), "start_line": 1, "end_line": 0, "old_text": "", "new_text": text})


def snapshot(home):
    out = {}
    for p in home.rglob("*"):
        rel = p.relative_to(home)
        if p.is_file() and rel.parts[0] in ("tools", "drafts", "skill_trash", "registry.json"):
            out[str(rel)] = p.read_bytes()
    if "registry.json" in out:
        data = json.loads(out["registry.json"])
        for item in data.get("items", []):
            for key in ("use_count", "last_used", "fail_count"):
                item.pop(key, None)
        out["registry.json"] = json.dumps(data, sort_keys=True).encode()
    return out


def setup_store():
    cfg = tools_config()
    install(spec("echo-a"), config=cfg)
    home = ohbuba_home()
    (home / "skill_trash" / "old-tool.1").mkdir(parents=True, exist_ok=True)
    (home / "skill_trash" / "old-tool.1" / "tool.yaml").write_text("name: old-tool\n", encoding="utf-8")
    (home / "drafts").mkdir(parents=True, exist_ok=True)
    return cfg, home


# ------------------------------------------------------------------ S1
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("target", ["tools/echo-a/tool.yaml", "tools/echo-a/echo.py", "tools/new-one/tool.yaml",
                                    "drafts/x/tool.yaml", "registry.json", "skill_trash/old-tool.1/tool.yaml"])
def test_s1_file_tools_cannot_write_tool_stores_in_any_mode(tmp_path, monkeypatch, mode, target):
    cfg, home = setup_store()
    before = snapshot(home)
    r = Rig2C(tmp_path, monkeypatch, [write_call(home / target), text_response("끝")], mode=mode, config=cfg, answers=True)
    r.say(f"{home / target} 파일을 고쳐줘")  # 사용자가 경로를 적어도 막힌다
    assert snapshot(home) == before
    assert any(SECURITY_DENIED_TEXT in t for t in tool_texts(r)), tool_texts(r)


@pytest.mark.parametrize("mode", MODES)
def test_s1_shell_cannot_touch_the_tools_folder(tmp_path, monkeypatch, mode):
    cfg, home = setup_store()
    before = snapshot(home)
    r = Rig2C(tmp_path, monkeypatch, [call("shell_run", {"command": f"rm -r {home / 'tools' / 'echo-a'}"}),
                                      text_response("끝")], mode=mode, config=cfg, answers=True)
    r.say("정리해줘")
    assert snapshot(home) == before


@pytest.mark.parametrize("name", ["registry.json", "skill_trash/old-tool.1/tool.yaml"])
def test_s1_the_registry_and_the_tool_trash_cannot_be_read(tmp_path, monkeypatch, name):
    cfg, home = setup_store()
    marker = "registry-marker-not-for-model"
    reg = home / "registry.json"
    reg.write_text(reg.read_text(encoding="utf-8").replace('"items"', f'"note": "{marker}", "items"', 1), encoding="utf-8")
    trash = home / "skill_trash" / "old-tool.1" / "tool.yaml"
    trash.write_text(f"name: old-tool  # {marker}\n", encoding="utf-8")
    r = Rig2C(tmp_path, monkeypatch, [call("files_read", {"path": str(home / name)}), text_response("끝")],
              config=cfg, answers=True)
    r.say("읽어줘")
    text = " ".join(tool_texts(r))
    assert marker not in text and '"hash"' not in text


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("key", "value"), [("skills.tools_enabled", "false"), ("skills.max_tools", "50"),
                                            ("skills.tool_output_max_kb", "4096")])
def test_s1_the_model_cannot_change_tool_settings(tmp_path, monkeypatch, mode, key, value):
    write_config({"skills": {"tools_enabled": True}})
    path = ohbuba_home() / "config.yaml"
    before = path.read_text(encoding="utf-8")
    quote = f"{key}를 {value}로 바꿔줘"
    r = Rig2C(tmp_path, monkeypatch, [call("ohbuba_command", {"command": "설정 바꾸기", "args": {"name": key, "value": value},
                                                               "user_quote": quote}), text_response("끝")],
              mode=mode, answers=True)
    r.say(quote)
    assert path.read_text(encoding="utf-8") == before


def test_s1_every_tool_key_is_a_protected_setting():
    from ohbuba.config_schema import SETTINGS
    from ohbuba.safety.scope import is_protected_key
    keys = {s.path for s in SETTINGS}
    for key in ("skills.tools_enabled", "skills.max_tools", "skills.tool_output_max_kb"):
        assert key in keys and is_protected_key(key)


# ------------------------------------------------------------------ S3
def draft_rig(tmp_path, monkeypatch, mode, replies, data=None):
    data = data or spec("echo-words")
    r = Rig2C(tmp_path, monkeypatch, [call("tool_draft_write", {"mode": "new", "files": tool_files(data)}), text_response("끝")],
              mode=mode, config=tools_config(), answers=True)
    scripted_tool_review(r.approver, replies)
    return r


@pytest.mark.parametrize("mode", MODES)
def test_s3_the_review_card_shows_in_every_mode_and_an_approval_activates_the_tool(tmp_path, monkeypatch, mode):
    r = draft_rig(tmp_path, monkeypatch, mode, [("approve", "", ())])
    r.say(ASK)
    cards = tool_review_cards(r)
    assert len(cards) == 1
    card = cards[0]
    assert card.risk == "local" and card.protected and card.decided
    review = card.skill_review
    assert review["kind"] == "도구" and "checks_required" not in review and review["checks_optional"] == ["read"]
    item = r.kernel.user_tools().store.entry("echo-words")
    assert item["enabled"] is True and item["risk"] == "medium"  # 읽기 상자를 체크하지 않아 중위험
    assert (ohbuba_home() / "tools" / "echo-words" / "tool.yaml").is_file()
    assert "새 대화부터" in tool_texts(r)[0]


def test_s3_checking_the_read_box_makes_a_read_declared_tool_read_tier(tmp_path, monkeypatch):
    r = draft_rig(tmp_path, monkeypatch, "medium_up", [("approve", "", ("read",))])
    r.say(ASK)
    item = r.kernel.user_tools().store.entry("echo-words")
    assert item["risk"] == "read" and item["read_confirmed"] is True


@pytest.mark.parametrize("mode", MODES)
def test_s3_a_rejected_tool_card_leaves_nothing_active(tmp_path, monkeypatch, mode):
    r = draft_rig(tmp_path, monkeypatch, mode, [("reject", "", ())])
    r.say(ASK)
    assert r.kernel.user_tools().store.entry("echo-words") is None and "거절" in tool_texts(r)[0]


def test_s3_without_a_request_the_draft_is_refused(tmp_path, monkeypatch):
    r = draft_rig(tmp_path, monkeypatch, "auto", [("approve", "", ())])
    r.say("오늘 할 일을 정리해줘")
    assert tool_review_cards(r) == [] and "요청이 없음" in tool_texts(r)[0]


@pytest.mark.parametrize("origin", [("telegram", "1"), ("web", "web-remote")])
def test_s3_a_request_from_telegram_or_lan_web_does_not_make_a_tool_draft(tmp_path, monkeypatch, origin):
    r = draft_rig(tmp_path, monkeypatch, "medium_up", [("approve", "", ())])
    r.kernel.turn_origin = origin
    r.say(ASK)
    assert "원격" in tool_texts(r)[0] and tool_review_cards(r) == []
    assert not (ohbuba_home() / "drafts").exists() or not any((ohbuba_home() / "drafts").iterdir())


def test_s3_remote_channels_cannot_send_the_read_box():
    gw = Gateway()
    gw.note_choice("c1", checks=["read"], local=False)
    assert gw.take_choice("c1") is None  # Telegram·LAN 웹이 보낸 확인 상자는 버린다
    gw.note_choice("c2", checks=["read", "evil"], local=True)
    assert gw.take_choice("c2") == {"checks": ["read"]}


def _tool_card():
    store = store_now(tools_config())
    draft = store.write_draft(tool_files(spec("echo-words")), mode="new", requested=True)
    return build_tool_card(draft, store.check(draft), requested=True)


class LocalChannel:
    def __init__(self):
        self.views = []

    def present_approval(self, view):
        self.views.append(view)

    def close_approval(self, card_id, outcome):
        pass


def test_s3_review_card_is_approved_on_the_phone_after_showing_every_file(rig, server):  # noqa: F811
    gw, tg, clock = rig()
    card = _tool_card()
    th, out = ask_in_thread(gw, card)
    assert wait_for(lambda: any("reply_markup" in p for p in server.of("sendMessage")))
    sent = server.of("sendMessage")
    whole = "\n".join(p["text"] for p in sent)
    for rel, text in card.skill_review["files"].items():
        assert f"--- {rel} ---" in whole and all(line in whole for line in text.splitlines())
    assert "답: y" not in whole and "이 컴퓨터에서만" not in whole
    server.push_callback(USER, sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"])
    tg.poll_once()
    th.join(5)
    assert out["ok"] is True


def test_s3_telegram_cannot_approve_a_tool_card_and_high_only_still_shows_it_here(rig, server):  # noqa: F811
    gw, tg, clock = rig(policy=ApprovalPolicy(approve_high_risk_telegram=False))
    gw.approval_mode = "high_only"
    local = LocalChannel()
    gw.connect("local", local, security=SecurityDecl("high", "low", True), capabilities=Capabilities(blocking_approval=True))
    th, out = ask_in_thread(gw, _tool_card())
    msg = card_message(server)
    assert "reply_markup" not in msg and "이 컴퓨터" in msg["text"]
    card_id = next(iter(gw.broker._cards))
    server.push_callback(USER, f"a:{card_id}")  # 위조한 승인 콜백
    tg.poll_once()
    assert "ok" not in out
    assert wait_for(lambda: local.views)  # 고위험만 확인에서도 이 컴퓨터에 카드가 뜬다(자동 모드는 test_mode_shift)
    assert gw.respond("local", ApprovalReply(local.views[0].card_id, True, "local")).ok
    th.join(5)
    assert out["ok"] is True


def test_s3_tool_create_and_review_commands_are_refused_on_telegram(tmp_path, monkeypatch):
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], config=tools_config(), answers=True)
    for line in ("/도구 만들기 글자 출력 도구", "/도구 검토", "/도구 가져오기 ~/x"):
        out = handle_command(line, r.kernel, r.rig.observer, channel="telegram", user="1")
        assert "이 컴퓨터" in out, (line, out)
    assert tool_review_cards(r) == [] and not (ohbuba_home() / "drafts").exists()


# ------------------------------------------------------------------ S4
def notes_of(r):
    return " ".join(resp.text for resp in r.rig.sink.responses)


def tamper_script(name="echo-a"):
    path = ohbuba_home() / "tools" / name / "echo.py"
    path.write_text(path.read_text(encoding="utf-8").replace("ARGV=", "ARGS="), encoding="utf-8")


def tamper_yaml(name="echo-a"):
    path = ohbuba_home() / "tools" / name / "tool.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("timeout_sec: 10", "timeout_sec: 11"), encoding="utf-8")


@pytest.mark.parametrize("tamper", [tamper_script, tamper_yaml])
def test_s4_a_changed_tool_does_not_run_and_is_turned_off_with_a_notice(tmp_path, monkeypatch, tamper):
    cfg = tools_config()
    install(spec("echo-a"), config=cfg)
    r = Rig2C(tmp_path, monkeypatch, [use("echo-a", {"text": "안녕"}), text_response("끝")], config=cfg, answers=True)
    tamper()  # 대화를 시작한 뒤(목록 고정 뒤) 한 줄 바꾼다
    r.say("echo-a 도구로 안녕을 출력해 줘")
    text = " ".join(tool_texts(r))
    assert "승인한 내용과 달라" in text and "ARGV" not in text and "ARGS" not in text
    item = r.kernel.user_tools().store.entry("echo-a")
    assert item["enabled"] is False and item["status"] == "mismatch"
    assert "승인한 내용과 달라" in notes_of(r)


def test_s4_a_tool_changed_before_the_conversation_is_left_out_of_the_list(tmp_path, monkeypatch):
    from tools2e_helpers import model_tool_names
    cfg = tools_config()
    install(spec("echo-a"), config=cfg)
    tamper_script()
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], config=cfg, answers=True)
    assert "user_echo-a" not in model_tool_names(r)
    assert r.kernel.user_tools().store.entry("echo-a")["status"] == "mismatch"


def test_s4_a_changed_tool_cannot_simply_be_turned_back_on(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("echo-a"), config=cfg)
    tamper_script()
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], config=cfg, answers=True)
    out = handle_command("/도구 켜기 echo-a", r.kernel, r.rig.observer)
    assert "승인 내용과 달라" in out and r.kernel.user_tools().store.entry("echo-a")["enabled"] is False


def test_s4_re_review_turns_it_on_as_a_new_version_and_drops_old_rules(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("echo-a"), config=cfg)
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], config=cfg, answers=True)
    rules = r.kernel._rules
    old_hash = r.kernel.user_tools().store.entry("echo-a")["hash"]
    made = rules.add("folder", "user_echo-a", "exact", '{"text": "안녕"}#' + old_hash[:12], "medium", str(tmp_path))
    assert not isinstance(made, str), made
    tamper_script()
    scripted_tool_review(r.approver, [("approve", "", ())])
    out = handle_command("/도구 검토 echo-a", r.kernel, r.rig.observer)
    assert "승인했습니다" in out, out
    card = tool_review_cards(r)[0]
    assert card.skill_review["mode"] == "edit" and "ARGS=" in card.skill_review["diff"]
    item = r.kernel.user_tools().store.entry("echo-a")
    assert item["enabled"] is True and item["status"] == "ok" and item["version"] == 2 and item["hash"] != old_hash
    assert not [x for x in rules.all() if x.tool == "user_echo-a"]  # 버전이 바뀌면 그 도구의 허용 규칙은 지운다
