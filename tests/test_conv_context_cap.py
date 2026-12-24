"""2F-54 PR 8a-3 커밋 4: 올린 맥락 상한은 그 대화의 것이다. 새 대화·`/정리`·이어가기는 설정 값에서 시작한다. 가짜 공급자만 쓴다."""

from __future__ import annotations

from fakes import ScriptedApprover, make_rig
from ohbuba.config import Config
from ohbuba.gateway.web.run import apply_context
from ohbuba.kernel.context import ConversationContext
from ohbuba.models.fake import text_response, tool_response
from test_2f57_context_spike import SPIKE, _config, _stopped_for_context
from test_web_kernel import CAP, NO_COMPACT, _over_cap_steps, cfg, make
from test_web_kernel import large_conversation as large_conversation  # noqa: F401  (픽스처)


def test_a_raise_approved_in_one_conversation_stays_in_that_conversation(tmp_path, large_conversation):
    approver = ScriptedApprover(True)
    rig, _ = make(tmp_path, _over_cap_steps(CAP + 5_000), approver=approver, general=False, config=cfg(**NO_COMPACT))
    rig.kernel.handle("무엇이든")
    assert len(approver.cards) == 1 and "이 대화 안에서만" in approver.cards[0].impact
    raised = rig.kernel._context_cap
    assert raised > CAP
    with rig.kernel.use_context(ConversationContext(session=None)):  # 다른 대화(다른 스레드)는 설정 값 그대로
        assert rig.kernel._context_cap == CAP
    assert rig.kernel._context_cap == raised  # 올린 대화는 그대로


def test_new_conversation_clean_and_continue_start_from_the_setting(tmp_path, large_conversation):
    approver = ScriptedApprover(True)
    rig, _ = make(tmp_path, _over_cap_steps(CAP + 5_000), approver=approver, general=False, config=cfg(**NO_COMPACT))
    rig.kernel.handle("무엇이든")
    first = rig.kernel.conversation_id
    assert rig.kernel._context_cap > CAP
    rig.kernel.new_conversation()  # [새 대화]와 /정리가 같은 동작이다
    assert rig.kernel._context_cap == CAP
    rig.kernel._context_cap = CAP * 2  # 다시 올린 뒤 이어가기
    rig.kernel.continue_conversation(first)
    assert rig.kernel._context_cap == CAP


def test_spike_rule_still_applies_with_the_per_conversation_cap(tmp_path):
    small = make_rig(tmp_path, [tool_response(("files_search", {"pattern": "x"}), input_tokens=SPIKE), text_response("끝")],
                     config=_config(), approver=ScriptedApprover(False))
    small.kernel._context_cap = 500_000
    small.kernel.new_conversation()  # 올린 값은 새 대화로 가지 않는다
    small.kernel.handle("무엇이든")
    assert small.sink.responses[0].outcome == "answer" and len(small.model.requests) == 2  # 대화가 작으면 멈추지 않는다
    (tmp_path / "big").mkdir()
    big = make_rig(tmp_path / "big", [tool_response(("files_search", {"pattern": "x"}), input_tokens=SPIKE), text_response("끝")],
                   config=_config(), approver=ScriptedApprover(False))
    big.kernel._context_cap = 500_000
    big.kernel.new_conversation()
    big.session.conversation += [{"role": "user", "content": "가" * 90_000}, {"role": "assistant", "content": "답"}]
    big.kernel.handle("무엇이든")
    _stopped_for_context(big)  # 대화도 크면 멈춘다


def test_settings_apply_clears_every_conversations_raised_cap(tmp_path):
    rig = make_rig(tmp_path, [text_response("끝")], config=Config())
    other = ConversationContext(session=None)
    assert rig.kernel.contexts  # 활성 컨텍스트를 만든다
    rig.kernel.__dict__["_contexts"].append(other)
    rig.kernel._context_cap = 300_000
    other.context_cap = 400_000
    assert apply_context(rig.kernel, 150_000)
    assert rig.kernel._context_cap == 150_000
    assert all(ctx.context_cap is None for ctx in rig.kernel.contexts)
    with rig.kernel.use_context(other):
        assert rig.kernel._context_cap == 150_000  # 다른 대화도 새 설정 값이 바로 적용된다
