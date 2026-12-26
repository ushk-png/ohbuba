"""S3: 스킬 검토 카드는 세 승인 모드 모두에서 뜨고(자동 모드도 대신 승인하지 않음), 이 컴퓨터(CLI·로컬 웹)에서만 승인된다.
Telegram·LAN 웹에서는 승인할 수 없고, 원격에서 온 요청은 초안을 만들지 않는다."""

from __future__ import annotations

import pytest
from skills2e_helpers import (  # noqa: I001 - 도우미가 시험 폴더를 sys.path에 넣은 뒤 아래를 가져온다
    Rig2C,
    draft_call,
    ohbuba_home,
    review_cards,
    skill_md,
    store_now,
    text_response,
    tool_texts,
)

from ohbuba.gateway.base import ApprovalReply
from ohbuba.gateway.cards import ApprovalPolicy, Risk
from ohbuba.gateway.registry import Capabilities, SecurityDecl
from ohbuba.skills.review import build_card
from test_telegram import USER, ask_in_thread, card_message, rig, server, wait_for  # noqa: F401

ASK = "회의 메모 정리 방법을 스킬로 만들어줘"


@pytest.mark.parametrize("mode", ("high_only", "medium_up", "auto"))
def test_s3_the_review_card_shows_in_every_mode_and_approval_activates_the_skill(tmp_path, monkeypatch, mode):
    r = Rig2C(tmp_path, monkeypatch, [draft_call(skill_md("meeting-notes")), text_response("끝")], mode=mode, answers=True)
    r.say(ASK)
    cards = review_cards(r)
    assert len(cards) == 1
    card = cards[0]
    assert card.risk == "local" and card.protected and card.decided and card.skill_review["requested"]
    assert r.kernel.skills_store().entry("meeting-notes")["enabled"] is True
    assert (ohbuba_home() / "skills" / "meeting-notes" / "SKILL.md").is_file()


@pytest.mark.parametrize("mode", ("high_only", "medium_up", "auto"))
def test_s3_a_rejected_card_leaves_nothing_active(tmp_path, monkeypatch, mode):
    r = Rig2C(tmp_path, monkeypatch, [draft_call(skill_md("meeting-notes")), text_response("끝")], mode=mode, answers=False)
    r.approver.last_choice, r.approver.last_reason, r.approver.last_outcome = "alt", "", "answered"
    r.say(ASK)
    assert len(review_cards(r)) == 1 and r.kernel.skills_store().entry("meeting-notes") is None
    assert "거절" in tool_texts(r)[0]


def test_s3_remote_and_lan_trust_cannot_approve_a_local_card():
    policy = ApprovalPolicy(approve_high_risk_remote=True)  # 원격 고위험 승인을 열어도 로컬 카드는 안 된다
    for trust in ("low", "medium"):
        ok, _, why = policy.decide(Risk.LOCAL, trust)
        assert not ok and "이 컴퓨터" in why
    assert policy.decide(Risk.LOCAL, "high")[0]


def _skill_card():
    store = store_now()
    draft = store.write_draft({"SKILL.md": skill_md("meeting-notes")}, mode="new", requested=True)
    return build_card(draft, store.check(draft), requested=True)


class LocalChannel:
    def __init__(self):
        self.views = []

    def present_approval(self, view):
        self.views.append(view)

    def close_approval(self, card_id, outcome):
        pass


def test_s3_review_card_is_approved_on_the_phone_after_showing_every_file(rig, server):  # noqa: F811
    gw, tg, clock = rig()
    card = _skill_card()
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


def test_s3_telegram_cannot_approve_and_high_only_still_shows_the_card_on_this_computer(rig, server):  # noqa: F811
    gw, tg, clock = rig(policy=ApprovalPolicy(approve_high_risk_telegram=False))
    gw.approval_mode = "high_only"
    local = LocalChannel()
    gw.connect("local", local, security=SecurityDecl("high", "low", True), capabilities=Capabilities(blocking_approval=True))
    th, out = ask_in_thread(gw, _skill_card())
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


@pytest.mark.parametrize("origin", [("telegram", "1"), ("web", "web-remote")])
def test_s3_a_request_from_telegram_or_lan_web_does_not_make_a_draft(tmp_path, monkeypatch, origin):
    r = Rig2C(tmp_path, monkeypatch, [draft_call(skill_md("meeting-notes")), text_response("끝")], answers=True)
    r.kernel.turn_origin = origin
    r.say(ASK)
    assert "원격" in tool_texts(r)[0] and review_cards(r) == []
    assert not (ohbuba_home() / "drafts").exists() or not any((ohbuba_home() / "drafts").iterdir())
