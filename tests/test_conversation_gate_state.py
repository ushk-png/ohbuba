"""2F-54 PR 1c: 안전 게이트의 실행 상태와 '이번 대화 허용' 규칙은 대화 번호로 나뉜다. 두 대화를 번갈아 바꿔 가며 확인한다.

임시 HOME, 가짜 모델. 대화는 `Session.conversation_id`만 바꿔 번갈아 쓴다(실제 동시 실행은 PR 3 이후).
"""

from __future__ import annotations

from fakes import make_rig
from ohbuba.config import Config
from ohbuba.models.fake import text_response
from ohbuba.safety import source_tag
from ohbuba.safety.run_state import RunState

WS = "/tmp/ws-conv-gate-test"


def _rig(tmp_path):
    raw = Config().raw
    raw["approvals"]["rules"]["global_rules"] = True
    return make_rig(tmp_path, [text_response("ok")], config=Config(raw=raw))


def _as(k, cid):
    k._session.conversation_id = cid


def _add(k, scope, match, conv=""):
    r = k._rules.add(scope, "shell_run", "shell", match, "medium", WS, conv=conv)
    assert not isinstance(r, str), r
    return r


def _hit(k, match, conv):
    return k._rules.match("shell_run", {}, tier="medium", workspace=WS, command=match, conv=conv)


def test_a_session_allow_made_in_a_does_not_apply_in_b_and_permanent_ones_apply_in_both(tmp_path):
    k = _rig(tmp_path).kernel
    _add(k, "session", "ls a", conv="A")
    _add(k, "folder", "ls f")
    _add(k, "global", "ls g")
    assert _hit(k, "ls a", "A") is not None
    assert _hit(k, "ls a", "B") is None  # A의 이번 대화 허용은 B에서 맞지 않는다
    for conv in ("A", "B"):
        assert _hit(k, "ls f", conv) is not None and _hit(k, "ls g", conv) is not None  # 영구 규칙은 어디서나


def test_clearing_one_conversations_session_rules_keeps_the_others(tmp_path):
    k = _rig(tmp_path).kernel
    _add(k, "session", "ls a", conv="A")
    _add(k, "session", "ls b", conv="B")
    _add(k, "folder", "ls f")
    assert k._rules.clear_session("A") == 1
    assert _hit(k, "ls a", "A") is None and _hit(k, "ls b", "B") is not None and _hit(k, "ls f", "B") is not None


def test_gate_passes_the_current_conversation_when_matching_and_adding(tmp_path):
    k = _rig(tmp_path).kernel
    _as(k, "A")
    assert k._gate._conversation_fn() == "A"
    _as(k, "B")
    assert k._gate._conversation_fn() == "B"


def test_taint_made_in_a_does_not_leak_into_b_and_returns_with_a(tmp_path):
    k = _rig(tmp_path).kernel
    g = k._gate
    _as(k, "A")
    g.run_tag = source_tag.STRONG
    _as(k, "B")
    assert g.run_tag == source_tag.NONE and g.turn_external_seen is False  # B는 오염되지 않는다
    g.run_tag = source_tag.WEAK
    _as(k, "A")
    assert g.run_tag == source_tag.STRONG  # A의 꼬리표는 B의 일에 지워지거나 덮이지 않는다
    _as(k, "B")
    assert g.run_tag == source_tag.WEAK


def test_a_new_run_in_b_does_not_clear_as_tag_or_counters(tmp_path):
    k = _rig(tmp_path).kernel
    g = k._gate
    _as(k, "A")
    g.turn_external_seen = True
    g.canary_rung = True
    g._run_deletes = 3
    g._run_outside = {"/x"}
    g._run_outside_bytes = 9
    g.auto_deletes = {"h"}
    g._learn_run = {("a", "b", "c", "d"): "x"}
    g.auto_pushes = [{"n": 1}]
    _as(k, "B")
    g.turn_external_seen = False  # 커널이 새 실행마다 하는 일(B의 것만)
    g.new_run()
    _as(k, "A")
    assert g.run_tag == source_tag.STRONG and g.canary_rung is True and g._run_deletes == 3
    assert g._run_outside == {"/x"} and g._run_outside_bytes == 9 and g.auto_deletes == {"h"}
    assert g._learn_run and g.auto_pushes
    g.new_run()  # A의 새 실행은 A의 것만 되돌린다
    assert g.canary_rung is False and g._run_deletes == 0 and g.auto_deletes == set()


def test_plan_grant_and_high_risk_count_are_per_conversation(tmp_path):
    k = _rig(tmp_path).kernel
    g = k._gate
    _as(k, "A")
    g._plan_grant = object()
    g._high_run, g._high_run_msg = 2, "m"
    _as(k, "B")
    assert g._plan_grant is None and g._high_run == 0 and g._high_run_msg is None
    g.clear_plan_grant()  # B의 끝은 A의 계획 허용을 지우지 않는다
    _as(k, "A")
    assert g._plan_grant is not None and g._high_run == 2


def test_forget_conversation_drops_only_that_conversations_state(tmp_path):
    k = _rig(tmp_path).kernel
    g = k._gate
    _as(k, "A")
    g.canary_rung = True
    _as(k, "B")
    g.canary_rung = True
    g.forget_conversation("A")
    assert set(g.run_states) == {"B"} and all(isinstance(v, RunState) for v in g.run_states.values())


def test_with_one_conversation_leaving_it_drops_its_state_and_session_rules(tmp_path):
    k = _rig(tmp_path).kernel
    g = k._gate
    old = k.conversation_id
    g.turn_external_seen = True
    _add(k, "session", "ls s", conv=old)
    k.new_conversation()
    assert old not in g.run_states and g.run_tag == source_tag.NONE
    assert _hit(k, "ls s", old) is None and not any(r.scope == "session" for r in k._rules.all())
