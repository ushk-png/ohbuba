"""2F-55 PR 2: 외부 글을 본 실행(출처 꼬리표가 붙은 실행)에서의 `memory_save`는 카드. 가짜 모델·가짜 웹·임시 HOME만 쓴다.

외부 글을 본 실행이 아니면 지금처럼 카드 없이 저장된다(회귀). 이메일 주소가 든 글을 거부하는 기존 동작은 그대로다."""

from __future__ import annotations

import httpx
import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.tools.base import ToolRegistry
from ohbuba.tools.registry import default_registry
from ohbuba.tools.web_fetch import WebFetch

PUBLIC = "93.184.216.34"
FETCH = ("web_fetch", {"url": "https://docs.example.com/guide"})
SAVE = ("memory_save", {"text": "사용자는 존댓말을 선호한다", "scope": "user", "evidence": "존댓말 답변을 선호해"})
USER_MSG = "존댓말 답변을 선호해. 안내 페이지도 읽어 줘"


def make(tmp_path, steps, approver=None, **kw):
    web = WebFetch(transport=httpx.MockTransport(lambda r: httpx.Response(200, headers={"content-type": "text/plain"}, text="안내")),
                   resolver=lambda h: [PUBLIC])
    base = default_registry()
    return make_rig(tmp_path, steps, approver=approver,
                    tools=ToolRegistry([base.get(n) for n in base.names if n != "web_fetch"] + [web]), **kw)


def saved(rig):
    return [e.text for e in rig.kernel._memory.store.active()]


def memory_cards(approver):
    return [c for c in approver.cards if c.tool == "memory_save"]


def test_untainted_run_saves_without_a_card(tmp_path):
    approver = ScriptedApprover(False)
    rig = make(tmp_path, [tool_response(SAVE), text_response("끝")], approver)
    rig.kernel.handle("존댓말 답변을 선호해")
    assert memory_cards(approver) == [] and saved(rig) == ["사용자는 존댓말을 선호한다"]  # 지금 동작(회귀)


@pytest.mark.usefixtures("confirm_high")
def test_tainted_run_asks_a_card_and_a_refusal_saves_nothing(tmp_path):
    approver = ScriptedApprover(False)
    rig = make(tmp_path, [tool_response(FETCH), tool_response(SAVE), text_response("끝")], approver)
    rig.kernel.handle(USER_MSG)
    cards = memory_cards(approver)
    assert len(cards) == 1 and "외부 글" in str(cards[0]) and "존댓말" in str(cards[0])  # 저장하려는 내용과 이유가 보인다
    assert saved(rig) == [] and not (ohbuba_home() / "memory" / "user.md").exists()
    tool_msgs = [m["content"] for m in rig.session.conversation if m["role"] == "tool"]
    assert any("허용되지 않음" in m or "거절" in m for m in tool_msgs[-1:])  # 모델에게는 거부 사실만


@pytest.mark.usefixtures("confirm_high")
def test_tainted_run_saves_after_approval_and_it_can_be_undone(tmp_path):
    approver = ScriptedApprover(True)
    rig = make(tmp_path, [tool_response(FETCH), tool_response(SAVE), text_response("끝")], approver)
    rig.kernel.handle(USER_MSG)
    assert len(memory_cards(approver)) == 1 and saved(rig) == ["사용자는 존댓말을 선호한다"]
    rig.kernel._memory.undo_last()
    assert saved(rig) == []


def test_a_tainted_conversation_does_not_make_the_next_one_ask(tmp_path):
    approver = ScriptedApprover(False)
    rig = make(tmp_path, [tool_response(FETCH), text_response("읽음")], approver)
    rig.kernel.handle("안내 페이지를 읽어 줘")
    rig.kernel.new_conversation()
    rig.model._steps.extend([tool_response(SAVE), text_response("끝")])
    rig.kernel.handle("존댓말 답변을 선호해")
    assert memory_cards(approver) == [] and saved(rig) == ["사용자는 존댓말을 선호한다"]  # 새 대화는 오염되지 않았다


@pytest.mark.usefixtures("confirm_high")
def test_a_tainted_second_conversation_asks_again(tmp_path):
    approver = ScriptedApprover(False)
    rig = make(tmp_path, [tool_response(FETCH), text_response("읽음")], approver)
    rig.kernel.handle("안내 페이지를 읽어 줘")
    rig.kernel.new_conversation()
    rig.model._steps.extend([tool_response(FETCH), tool_response(SAVE), text_response("끝")])
    rig.kernel.handle(USER_MSG)
    assert len(memory_cards(approver)) == 1 and saved(rig) == []


def test_email_address_is_still_rejected_by_the_tool_in_an_untainted_run(tmp_path):
    bad = ("memory_save", {"text": "보고서는 a@b.example 로도 보낸다", "scope": "user", "evidence": "존댓말 답변을 선호해"})
    approver = ScriptedApprover(False)
    rig = make(tmp_path, [tool_response(bad), text_response("끝")], approver)
    rig.kernel.handle("존댓말 답변을 선호해")
    assert saved(rig) == []
    tool_msgs = [m["content"] for m in rig.session.conversation if m["role"] == "tool"]
    assert any("이메일" in m or "메일" in m for m in tool_msgs)


def _auto_hub():
    from ohbuba.gateway.hub import Gateway
    from ohbuba.gateway.registry import Capabilities
    from test_rev22_approval_scope import LOCAL, DenyChannel

    gw, ch = Gateway(), DenyChannel()
    gw.connect("local", ch, security=LOCAL, capabilities=Capabilities(blocking_approval=True))
    gw.approval_mode = gw.approval_default = "auto"
    return gw, ch


def test_auto_mode_saves_without_a_card(tmp_path):
    # 자동 모드는 정 어쩔 수 없을 때만 카드(사용자 결정 2026-12-26): 기억은 `/기억 되돌리기`로 지울 수 있어 알림으로 내린다
    gw, ch = _auto_hub()
    rig = make(tmp_path, [tool_response(FETCH), tool_response(SAVE), text_response("끝")], gw)
    rig.kernel.handle(USER_MSG)
    assert [v.card for v in ch.views] == [] and len(saved(rig)) == 1


@pytest.mark.usefixtures("confirm_high")
def test_approved_tainted_saves_are_not_counted_for_learning_suggestions(tmp_path):
    approver = ScriptedApprover(True)
    steps = []
    for n in range(4):
        steps += [tool_response(FETCH), tool_response(("memory_save", {"text": f"사용자는 존댓말을 선호한다 {n}", "scope": "user",
                                                                      "evidence": "존댓말 답변을 선호해"})), text_response("끝")]
    rig = make(tmp_path, steps, approver)
    for _ in range(4):
        rig.kernel.handle(USER_MSG)
    assert len(memory_cards(approver)) == 4
    assert rig.kernel._gate._approved_kinds == {} and not any("규칙으로" in n for n in rig.kernel._gate._notes)
