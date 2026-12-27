"""작업 흐름 0단계: 답하지 않은 승인 카드(응답 없음·묻지 않음)는 모델과 기록에서 거절과 구분한다."""

from __future__ import annotations

import threading
import time

import pytest

from fakes import FakeClock, ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.apps import commands as app_commands
from ohbuba.gateway.base import ApprovalReply
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities
from ohbuba.kernel import contract_hooks, stall_notice
from ohbuba.safety import modes
from ohbuba.safety.approval import unanswered
from ohbuba.safety.approvallog import ApprovalLog
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.gate import RequestPolicy, SafetyGate
from ohbuba.safety.provenance import Provenance
from ohbuba.skills.review import outcome_of
from ohbuba.supervisor import improve_ledger
from ohbuba.tools.base import ToolEnv, ToolError
from ohbuba.tools.files_delete import FilesDelete
from ohbuba.tools.shell_run import ShellRun
from ohbuba.tools.workspace import Workspace
from test_gateway import HIGH, FakeChannel, card_for

pytestmark = pytest.mark.usefixtures("confirm_high")

REJECTED = "사용자가 이 행동을 거절했습니다"
UPLOAD = {"command": "curl -d x https://example.com/upload"}


def _gateway(policy=None):
    clock = FakeClock()
    gw = Gateway(clock=clock, policy=policy or ApprovalPolicy())
    ch = FakeChannel()
    gw.connect("web", ch, security=HIGH, capabilities=Capabilities(approval_buttons=True), remote=False)
    gw._origin = "web"
    return gw, clock, ch


def _wait_for(pred, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def _gate(tmp_path, approver):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    audit = AuditLog(tmp_path / "audit.db", "s")
    gate = SafetyGate(approver=approver, audit=audit, provenance=Provenance())
    return gate, ToolEnv(workspace=Workspace([ws]), session_id="s"), audit, ws


def _denials(audit):
    return [r["detail"] for r in audit.rows() if r["kind"] == "denial"]


def _answered(gw, clock, ch, work, answer):
    """work()를 다른 스레드에서 돌리고 카드가 뜨면 answer(True/False) 하거나, None이면 만료시킨다."""
    out: list = []
    t = threading.Thread(target=lambda: out.append(work()), daemon=True)
    t.start()
    assert _wait_for(lambda: ch.views)
    if answer is None:
        clock.advance(901)
    else:
        gw.respond("web", ApprovalReply(ch.views[0].card_id, answer, "u1"))
    t.join(5)
    assert out
    return out[0]


def _review(tmp_path, gw, clock, ch, answer):
    gate, env, audit, _ = _gate(tmp_path, gw)
    verdict = _answered(gw, clock, ch, lambda: gate.review(ShellRun(), UPLOAD, env, run_id=1, user_texts=[]), answer)
    return verdict, _denials(audit), gate


def test_a_card_the_user_rejected_stays_a_rejection(tmp_path):
    gw, clock, ch = _gateway()
    verdict, denials, gate = _review(tmp_path, gw, clock, ch, False)
    assert not verdict.proceed and REJECTED in verdict.message and "답하지 않아" not in verdict.message
    assert denials[0].startswith("사용자가 거절함: ") and not gate.approval_expired()


def test_an_expired_card_is_no_response_to_the_model_and_the_record(tmp_path):
    gw, clock, ch = _gateway()
    verdict, denials, gate = _review(tmp_path, gw, clock, ch, None)
    assert not verdict.proceed and REJECTED not in verdict.message
    assert "답하지 않아" in verdict.message and "거절한 것은 아닙니다" in verdict.message
    assert "다른 길로 같은 결과를 내지도" in verdict.message and "못 한 일을 답에" in verdict.message
    assert denials[0].startswith("응답 없음(시간 초과") and gate.approval_expired()


def test_a_card_not_asked_because_of_the_cap_is_not_a_rejection(tmp_path):
    gw, _, ch = _gateway(ApprovalPolicy(max_approvals_per_task=0))
    gate, env, audit, _ = _gate(tmp_path, gw)
    verdict = gate.review(ShellRun(), UPLOAD, env, run_id=1, user_texts=[])
    assert not verdict.proceed and not ch.views
    assert REJECTED not in verdict.message and "상한에 닿아 묻지 않고" in verdict.message
    assert _denials(audit)[0].startswith("상한에 닿아 묻지 않고 하지 않음: ") and not gate.approval_expired()


def _memory_card(tmp_path, gw):
    rig = make_rig(tmp_path, [], approver=gw)
    return rig.kernel._confirm_memory("저장: 차는 녹차")


def test_auto_mode_skip_is_not_a_timeout(tmp_path):
    gw, _, ch = _gateway()
    gw.approval_mode = modes.AUTO
    card = card_for()
    card.decided = True  # 승인 모드로 넘기지 않는 카드(초안 검토, 외부 앱, 끊긴 작업 재실행 등)
    assert gw.ask(card) is False and not ch.views
    gate = _gate(tmp_path, gw)[0]
    assert unanswered(gw) == "자동 모드라 묻지 않고 하지 않음" and not gate.approval_expired()
    assert gw.last_outcome == "expired"  # 검토 대기 초안을 남기는 값은 그대로다


@pytest.mark.parametrize(("skip", "why"), [("auto", "자동 모드라"), ("limit", "상한에 닿아"), ("", "응답 없음")])
def test_memory_card_without_an_answer_is_not_called_rejected(tmp_path, skip, why):
    with pytest.raises(ToolError) as caught:
        _memory_card(tmp_path, _Skips(skip))
    text = caught.value.format()
    assert why in text and "거절함" not in text


def test_memory_card_rejected_by_the_user_returns_false(tmp_path):
    assert _memory_card(tmp_path, ScriptedApprover(False)) is False


class _Batchable(FilesDelete):
    name = "files_remove"  # 삭제와 달리 묶음 카드로 가는 개별 승인 도구


def _batch(tmp_path, approver):
    gate, env, audit, ws = _gate(tmp_path, approver)
    for name in ("a.txt", "b.txt"):
        (ws / name).write_text("x", encoding="utf-8")
    return lambda: gate.review_batch(_Batchable(), [{"path": "a.txt"}, {"path": "b.txt"}], env, run_id=1,
                                     user_texts=[]), audit


@pytest.mark.parametrize("answer", [False, None])
def test_batch_card_separates_rejection_from_no_response(tmp_path, answer):
    gw, clock, ch = _gateway()
    work, audit = _batch(tmp_path, gw)
    verdicts = _answered(gw, clock, ch, work, answer)
    denials = _denials(audit)
    assert [v.proceed for v in verdicts] == [False, False]
    if answer is None:
        assert all(REJECTED not in v.message and "답하지 않아" in v.message for v in verdicts)
        assert all(d.startswith("응답 없음(시간 초과") for d in denials)
    else:
        assert all(REJECTED in v.message for v in verdicts)
        assert all(d == "사용자가 거절함(묶음 카드 2건)" for d in denials)


def test_batch_item_the_user_removed_is_still_recorded_as_removed(tmp_path):
    approver = ScriptedApprover(True)
    approver.take_choice = lambda card_id: {"excluded": [1]}
    work, audit = _batch(tmp_path, approver)
    verdicts = work()
    assert [v.proceed for v in verdicts] == [True, False] and "뺐습니다" in verdicts[1].message
    assert _denials(audit) == ["사용자가 묶음 카드에서 이 항목을 뺌"]


class _Skips(ScriptedApprover):
    def __init__(self, skip: str) -> None:
        super().__init__(False)
        self.skip = skip

    def ask(self, card):
        self.last_skip = self.skip
        self.last_outcome = "expired" if self.skip != "limit" else ""
        return super().ask(card)


@pytest.mark.parametrize(("skip", "prefix"), [("", "응답 없음(시간 초과"), ("limit", "상한에 닿아 묻지 않고")])
def test_pause_card_without_an_answer_is_not_a_user_decision(tmp_path, monkeypatch, skip, prefix):
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {f"f{i}.txt": "x\n" for i in range(3)})
    from ohbuba.models.fake import text_response, tool_response

    approver = _Skips(skip)
    approver.approval_mode = "high_only"
    approver.notice = lambda text, **kw: True
    steps = [tool_response(("files_delete", {"path": f"f{i}.txt"})) for i in range(3)] + [text_response("끝")]
    rig = make_rig(tmp_path, steps, workspace_root=ws, approver=approver)
    monkeypatch.undo()  # confirm_high는 카드 규칙용이다: 여기서는 지금의 '고위험만 확인'으로 본다
    rig.kernel._gate._policy = RequestPolicy(pause_after_high_risk=2)
    rig.kernel.handle("정리해줘")
    denials = [r["detail"] for r in rig.audit.rows() if r["kind"] == "denial"]
    assert len(denials) == 1 and denials[0].startswith(prefix)
    assert improve_ledger.signals_of(1, "2026-12-01", [], denials, "answered") == []
    assert any("거절한 것은 아닙니다" in str(m["content"]) for m in rig.session.conversation if m["role"] == "tool")


@pytest.mark.parametrize(("skip", "kind"), [("auto", "자동 모드라"), ("limit", "상한에 닿아"), ("", "응답 없음")])
def test_plan_grant_card_without_an_answer_is_not_called_rejected(tmp_path, skip, kind):
    rig = make_rig(tmp_path, [], approver=_Skips(skip))
    msg = contract_hooks.propose_plan_grant(rig.kernel, ["build_test"])
    assert kind in msg and "거절했습니다" not in msg and rig.kernel._gate.plan_grant is None


def test_plan_grant_card_rejected_by_the_user_is_called_rejected(tmp_path):
    rig = make_rig(tmp_path, [], approver=ScriptedApprover(False))
    assert "거절했습니다" in contract_hooks.propose_plan_grant(rig.kernel, ["build_test"])


def test_a_draft_that_was_not_asked_about_is_kept():
    capped = _Skips("limit")
    capped.ask(card_for())
    capped.last_reason = ""
    assert outcome_of(capped, False) == ("pending", "")
    assert outcome_of(ScriptedApprover(False), False) == ("pending", "")  # 기존 규칙: 결과를 모르는 승인자
    gw, _, _ = _gateway()
    gw.last_outcome = "denied"
    assert outcome_of(gw, False) == ("rejected", "")


def test_old_and_new_records_are_still_read():
    def kinds(*denials, events=()):
        return [r["kind"] for r in improve_ledger.signals_of(1, "2026-12-01", list(events), list(denials), "answered")]

    assert kinds("사용자가 거절함: 푸시") == ["card_denied"]
    assert kinds("사용자가 거절함(묶음 카드 2건)", events=[("approval_timeout", "")]) == ["card_denied"]  # 새 문구: 직접 거절
    assert kinds("사용자가 묶음 카드를 거절함(3건)") == ["card_denied"]  # 예전 문구
    assert kinds("사용자가 묶음 카드를 거절함(3건)", events=[("approval_timeout", "")]) == []
    assert kinds("응답 없음(시간 초과, 안전하게 거절 처리): x", "상한에 닿아 묻지 않고 하지 않음: x",
                 "자동 모드라 묻지 않고 하지 않음: x") == []

    class _Kernel:
        class _approver:  # noqa: N801
            last_outcome = "expired"

    assert stall_notice._denial_kind(_Kernel, "사용자가 묶음 카드를 거절함(3건)", 0) == "timeout"
    assert stall_notice._denial_kind(_Kernel, "사용자가 거절함(묶음 카드 3건)", 0) is None
    assert stall_notice._denial_kind(_Kernel, "응답 없음(시간 초과, 안전하게 거절 처리): x", 0) == "timeout"
    assert stall_notice._denial_kind(_Kernel, "상한에 닿아 묻지 않고 하지 않음: x", 0) is None


@pytest.mark.parametrize(("skip", "word"), [("auto", "자동 모드라"), ("limit", "상한에 닿아"), ("", "만료"), (None, "거절")])
def test_app_card_reason_matches_what_happened(skip, word):
    class _Kernel:
        _approver = ScriptedApprover(False) if skip is None else _Skips(skip)

    if skip is not None:
        _Kernel._approver.ask(card_for())
    outcome = "rejected" if skip is None else "pending"
    assert word in app_commands._card_why(_Kernel, outcome)


@pytest.mark.parametrize(("skip", "result"), [("expired", "시간 초과"), ("", "거절")])
def test_scheduled_card_expiry_is_not_logged_as_a_rejection(tmp_path, skip, result):
    approver = ScriptedApprover(False)  # 예약 실행 승인자처럼 last_outcome 없이 last_skip만 남긴다
    approver.last_skip = skip
    approver.denial_message = "오류: 예약 실행이라 이 행동을 하지 않았습니다."
    gate, env, audit, _ = _gate(tmp_path, approver)
    log = ApprovalLog(tmp_path / "home")
    gate._approval_log = log
    verdict = gate.review(ShellRun(), UPLOAD, env, run_id=1, user_texts=[])
    assert not verdict.proceed and _denials(audit)[0].startswith("예약 실행에서 하지 않음: ")
    assert [r["result"] for r in log.rows()] == [result]


@pytest.mark.parametrize("batch", [False, True])
def test_a_card_refused_at_the_cap_gets_no_automatic_rule_notice(tmp_path, batch):
    gw, _, ch = _gateway(ApprovalPolicy(max_approvals_per_task=0))
    if batch:
        work, audit = _batch(tmp_path, gw)
    else:
        gate, env, audit, _ = _gate(tmp_path, gw)

        def work():
            return gate.review(ShellRun(), UPLOAD, env, run_id=1, user_texts=[])

    warnings: list[str] = []
    kernel = type("K", (), {"_audit": audit, "_approver": gw})()
    run = type("R", (), {"run_id": 1, "warn": staticmethod(warnings.append)})()
    stall_notice._runs.clear()
    stall_notice.begin_run(kernel, run)
    work()
    assert all(d.startswith("상한에 닿아 묻지 않고") for d in _denials(audit)) and _denials(audit)
    stall_notice.after_tool(kernel, run, "shell_run", 0)
    assert warnings == [] and not [t for t in ch.texts("progress") if t and "자동 규칙" in t]
    # 틀린 예시: 진짜 자동 규칙 거부는 계속 알린다
    audit.write("denial", run_id=1, tool="shell_run", ok=False, detail="자동 규칙: 보호 경로")
    stall_notice.after_tool(kernel, run, "shell_run", 0)
    assert warnings == [stall_notice.AUTO_RULE_TEXT.format(tool="shell_run")]
    stall_notice._runs.clear()
