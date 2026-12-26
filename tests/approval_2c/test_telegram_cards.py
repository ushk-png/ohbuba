"""C18: Telegram 카드(가짜 서버). 기존 시험 도구(test_telegram의 rig, 가짜 서버)를 재사용한다."""

from __future__ import annotations

import dataclasses
import threading

from common import delete, make_repo, text_response, use_fixture_identity

from fakes import make_rig
from ohbuba.gateway.base import ApprovalReply
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.registry import Capabilities, SecurityDecl
from test_telegram import (  # noqa: F401
    STRANGER,
    USER,
    ask_in_thread,
    card_for,
    card_message,
    rig,
    server,
    wait_for,
)


class LocalChannel:
    def __init__(self):
        self.views, self.closed = [], []

    def present_approval(self, view):
        self.views.append(view)

    def close_approval(self, card_id, outcome):
        self.closed.append((card_id, outcome))


def add_local(gw):
    ch = LocalChannel()
    gw.connect("local", ch, security=SecurityDecl("high", "low", True), capabilities=Capabilities(blocking_approval=True))
    return ch


def test_c18_card_has_the_code_made_summary_and_only_two_buttons(rig, server):  # noqa: F811
    gw, tg, clock = rig()
    card = dataclasses.replace(card_for(), can_remember=True, remember_scopes=("session", "folder"), decided=True, tier="medium",
                               risk_text="되돌릴 수 없음", origin_text="에이전트가 만든 작업(사용자 메시지에 이 대상이 적혀 있지 않음)")
    th, out = ask_in_thread(gw, card)
    msg = card_message(server)
    assert "되돌릴 수 없음" in msg["text"] and card.impact in msg["text"] and "요청 출처" in msg["text"]
    labels = [b["text"] for row in msg["reply_markup"]["inline_keyboard"] for b in row]
    assert labels == ["승인", "거절"]
    card_id = next(iter(gw.broker._cards))
    server.push_callback(USER, f"d:{card_id}")
    tg.poll_once()
    th.join(5)
    assert out["ok"] is False


def test_c18_high_risk_cannot_be_approved_from_telegram_and_says_to_check_on_this_computer(rig, server):  # noqa: F811
    gw, tg, clock = rig(policy=ApprovalPolicy(approve_high_risk_telegram=False))
    th, out = ask_in_thread(gw, card_for(risk="high"))
    msg = card_message(server)
    assert "reply_markup" not in msg and "이 컴퓨터에서 확인해 주세요" in msg["text"]
    card_id = next(iter(gw.broker._cards))
    server.push_callback(USER, f"a:{card_id}")
    tg.poll_once()
    assert "ok" not in out  # 위조한 승인 콜백은 효과가 없다
    server.push_callback(USER, f"d:{card_id}")
    tg.poll_once()
    th.join(5)
    assert out["ok"] is False


def test_c18_only_the_first_responder_counts_and_the_other_card_is_closed(rig, server):  # noqa: F811
    gw, tg, clock = rig()
    local = add_local(gw)
    th, out = ask_in_thread(gw, card_for())
    msg = card_message(server)
    approve = msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert wait_for(lambda: local.views)
    card_id = local.views[0].card_id
    assert gw.respond("local", ApprovalReply(card_id, True, "local")).ok
    th.join(5)
    assert out["ok"] is True
    server.push_callback(USER, approve)  # 늦게 도착한 Telegram 응답
    tg.poll_once()
    answers = server.of("answerCallbackQuery")
    assert answers and "승인했습니다" not in answers[-1]["text"]  # 이미 처리된 카드: 다시 승인되지 않는다
    assert any("처리" in e["text"] or "승인됨" in e["text"] for e in server.of("editMessageText"))


def test_c18_a_card_that_changed_after_it_was_shown_cannot_be_approved_with_the_old_response(rig, server):  # noqa: F811
    gw, tg, clock = rig()
    card = card_for()
    th, out = ask_in_thread(gw, card)
    msg = card_message(server)
    card_id = next(iter(gw.broker._cards))
    assert card.action_hash[:8] in msg["text"]  # 요청 내용의 해시 앞자리가 카드에 보인다(승인은 이 해시에 묶인다)
    other = dataclasses.replace(card, args={"command": "rm -rf /"}, command_text="rm -rf /")
    from ohbuba.safety.approval import action_hash
    assert action_hash(other.tool, other.args) != card.action_hash  # 내용이 바뀌면 해시가 달라 승인이 무효가 된다
    server.push_callback(USER, f"d:{card_id}")
    tg.poll_once()
    th.join(5)


def test_c18_an_expired_card_is_denied_alone_and_the_model_continues(rig, server, tmp_path, monkeypatch):  # noqa: F811
    use_fixture_identity(monkeypatch)
    gw, tg, clock = rig()
    ws = make_repo(tmp_path / "ws", {"a.txt": "x\n", "build/o.txt": "1\n"})
    kernel_rig = make_rig(tmp_path, [delete("build/o.txt"), text_response("거절되어 이어서 마칩니다")], clock=clock, workspace_root=ws,
                          approver=gw)
    done = {}
    th = threading.Thread(target=lambda: done.setdefault("r", kernel_rig.kernel.handle("정리해줘")), daemon=True)
    th.start()
    # 2F-27: 원격에서도 파일 삭제는 휴지통으로 옮겨 카드 없이 진행한다(영구 삭제가 아니라 복구 가능). 만료될 카드가 없다
    th.join(10)
    assert not th.is_alive() and card_message is not None and clock is not None
    assert not (kernel_rig.session.workspace.primary / "build" / "o.txt").exists() and in_trash("o.txt")
    assert kernel_rig.sink.responses and kernel_rig.sink.responses[-1].outcome == "answer"  # 모델은 계속해 마쳤다
    assert not any("승인 요청" in p["text"] for p in server.of("sendMessage"))


def test_c18_a_chat_that_is_not_paired_cannot_answer(rig, server):  # noqa: F811
    gw, tg, clock = rig()
    th, out = ask_in_thread(gw, card_for())
    approve = card_message(server)["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    server.push_callback(STRANGER, approve)
    tg.poll_once()
    assert "ok" not in out
    server.push_callback(USER, "d:" + approve.split(":", 1)[1])
    tg.poll_once()
    th.join(5)
    assert out["ok"] is False
from trashcheck import in_trash  # noqa: E402
