"""2F-54 PR 1a: 대화 하나의 상태는 대화 컨텍스트 하나를 통해서만 오간다(동작 불변). 가짜 모델, 임시 HOME."""

from __future__ import annotations

from fakes import make_rig
from ohbuba.kernel.context import ConversationContext
from ohbuba.kernel.loop import Kernel
from ohbuba.models.fake import text_response

FIELDS = {"_session": "session", "_run": "run", "_env": "env", "_paused": "paused", "_model_name": "model_name",
          "_reasoning": "reasoning", "_pending_model": "pending_model"}


def _kernel(tmp_path):
    return make_rig(tmp_path, [text_response("답"), text_response("답2")]).kernel


def test_exactly_one_context_and_it_holds_the_session_and_env(tmp_path):
    k = _kernel(tmp_path)
    assert len(k.contexts) == 1 and isinstance(k.contexts[0], ConversationContext)
    ctx = k.contexts[0]
    assert ctx.session is k._session and ctx.env is k._env and ctx.run is None and ctx.paused is None
    assert ctx.model_name == k._model_name


def test_state_is_not_stored_on_the_kernel_itself(tmp_path):
    k = _kernel(tmp_path)
    for name in FIELDS:
        assert name not in k.__dict__, name  # 커널 객체에 따로 두지 않고 컨텍스트에만 있다
        assert isinstance(getattr(Kernel, name), property)


def test_every_read_and_write_goes_through_the_one_context(tmp_path):
    k = _kernel(tmp_path)
    ctx = k.contexts[0]
    marker = object()
    for name, field in FIELDS.items():
        old = getattr(k, name)
        setattr(k, name, marker)  # 커널로 쓰면 컨텍스트에서 보이고
        assert getattr(ctx, field) is marker and getattr(k, name) is marker
        setattr(ctx, field, old)  # 컨텍스트로 쓰면 커널에서 보인다
        assert getattr(k, name) is old


def test_bare_kernel_shell_still_works_and_gets_its_own_single_context():
    k = Kernel.__new__(Kernel)
    k._run = "r"
    assert len(k.contexts) == 1 and k.contexts[0].run == "r" and k._run == "r"


def test_conversation_switch_keeps_one_context_and_listener_payload(tmp_path):
    k = _kernel(tmp_path)
    got = []
    k.conversation_listeners.append(lambda cid, reason: got.append((cid, reason)))
    old_session = k._session
    cid = k.new_conversation()
    assert got == [(cid, "new")] and k.conversation_id == cid
    assert len(k.contexts) == 1 and k.contexts[0].session is k._session is old_session  # 같은 대화 객체를 계속 쓴다(동작 불변)
