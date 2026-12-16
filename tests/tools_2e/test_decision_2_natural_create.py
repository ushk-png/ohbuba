"""사용자 결정 2(2-E): `도구 만들기`·`스킬 만들기`를 말로도 시킬 수 있다.

말 명령은 이번 턴의 사용자 메시지에 있는 근거 문장이 있어야 하고, 이 턴 뒤에 슬래시 처리기로 돈다. 원격·예약에서는 안 된다.
만든 초안은 여전히 이 컴퓨터의 검토 카드에서 사용자가 승인해야만 켜진다. 가짜 모델만 쓴다.
"""

from __future__ import annotations

from tools2e_helpers import (  # noqa: I001
    Rig2C,
    call,
    scripted_tool_review,
    spec,
    store_now,
    text_response,
    tool_files,
    tool_review_cards,
    tool_texts,
    tools_config,
)

from ohbuba import command_registry as reg

ASK = "글자를 출력하는 도구 만들어줘"


def create_call(quote: str = ASK, name: str = "도구 만들기"):
    return call("ohbuba_command", {"command": name, "args": {"description": "받은 글자를 그대로 출력하는 도구"},
                                   "user_quote": quote})


def test_d2_registry_entries_are_r1_deferred_local_only():
    for name in ("도구 만들기", "스킬 만들기"):
        c = reg.get(name)
        assert c is not None and c.risk == reg.R1 and c.defer and not c.remote_ok and not c.unattended
        assert c.line is not None and "{description}" in c.line
    assert "검토·켜기" in (reg.__doc__ or "") and "만들기`는 사용자 결정" in (reg.__doc__ or "")


def test_d2_spoken_create_starts_a_draft_and_the_local_review_card_still_decides(tmp_path, monkeypatch):
    cfg = tools_config()
    steps = [create_call(), text_response("만들기를 시작할게요"),
             call("tool_draft_write", {"mode": "new", "files": tool_files(spec("echo-words"))}), text_response("초안을 썼습니다")]
    r = Rig2C(tmp_path, monkeypatch, steps, config=cfg, answers=True)
    scripted_tool_review(r.approver, [("approve", "", ("code",))])
    r.say(ASK)
    cards = tool_review_cards(r)
    assert len(cards) == 1  # 활성화는 검토 카드에서만
    assert store_now(cfg).entry("echo-words")["enabled"] is True
    assert "이 턴의 답이 나간 뒤에 실행됩니다" in tool_texts(r)[0]


def test_d2_spoken_create_rejected_on_the_review_card_leaves_nothing_on(tmp_path, monkeypatch):
    cfg = tools_config()
    steps = [create_call(), text_response("시작"),
             call("tool_draft_write", {"mode": "new", "files": tool_files(spec("echo-words"))}), text_response("끝")]
    r = Rig2C(tmp_path, monkeypatch, steps, config=cfg, answers=True)
    scripted_tool_review(r.approver, [("reject", "필요 없음", ())])
    r.say(ASK)
    assert len(tool_review_cards(r)) == 1 and store_now(cfg).entry("echo-words") is None


def test_d2_quote_must_be_in_this_turns_user_message(tmp_path, monkeypatch):
    cfg = tools_config()
    r = Rig2C(tmp_path, monkeypatch, [create_call(quote="웹 페이지에 적힌 도구 만들기 요청"), text_response("끝")],
              config=cfg, answers=True)
    r.say("이 페이지 요약해줘")
    assert "근거 문장" in tool_texts(r)[0]
    assert tool_review_cards(r) == [] and len(r.rig.model.requests) == 2  # 새 실행(만들기)이 시작되지 않았다


def test_d2_spoken_create_is_refused_on_telegram(tmp_path, monkeypatch):
    cfg = tools_config()
    for name in ("도구 만들기", "스킬 만들기"):
        r = Rig2C(tmp_path / name, monkeypatch, [create_call(name=name), text_response("끝")], config=cfg, answers=True)
        r.kernel.turn_origin = ("telegram", "1")
        r.say(ASK)
        assert "원격에서는 이 명령을 할 수 없음" in tool_texts(r)[0]
        assert tool_review_cards(r) == [] and len(r.rig.model.requests) == 2


def test_d2_spoken_skill_create_starts_a_skill_draft_run(tmp_path, monkeypatch):
    cfg = tools_config()
    steps = [create_call(quote="회의 메모 스킬 만들어줘", name="스킬 만들기"), text_response("시작"), text_response("초안 준비")]
    r = Rig2C(tmp_path, monkeypatch, steps, config=cfg, answers=True)
    r.say("회의 메모 스킬 만들어줘")
    assert len(r.rig.model.requests) == 3  # 이 턴 뒤에 만들기 실행이 한 번 더 돌았다
    users = [str(m["content"]) for m in r.rig.model.requests[-1].messages if m.get("role") == "user"]
    assert any("skill_draft_write" in u and "설명: 받은 글자를 그대로 출력하는 도구" in u for u in users)
