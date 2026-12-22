"""Rev 2.5 검토 후속: 묶음 카드 승인(실제 게이트웨이), 예약 결과의 기억 설정 줄, LAN 웹의 /기억, 확인 카드 문구."""

from __future__ import annotations

import test_2b_followup as followup
from fakes import make_rig
from ohbuba.commands import handle_command
from ohbuba.gateway.base import ApprovalReply
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities
from ohbuba.models.fake import text_response, tool_response
from ohbuba.schedule.nongit import ACK_NOTE
from test_rev22_approval_scope import LOCAL, DenyChannel
from test_rev25_safety_followup import _run, clock, isolated  # noqa: F401,F811


class Approve(DenyChannel):
    def present_approval(self, view):
        self.views.append(view)
        return ApprovalReply(view.card_id, True, "local")


def test_batch_delete_card_approved_through_the_real_gateway_runs_the_deletes(tmp_path):
    """이전에는 묶음 카드의 해시가 게이트웨이의 실행 직전 대조와 달라, 승인해도 '거절'로 바뀌어 아무것도 지워지지 않았다."""
    ws = tmp_path / "plain"
    ws.mkdir()
    names = [f"old_{i}.tmp" for i in range(1, 6)]
    for n in names:
        (ws / n).write_text("x\n", encoding="utf-8")
    (ws / "recent.txt").write_text("r\n", encoding="utf-8")
    gw = Gateway()
    ch = Approve()
    gw.connect("local", ch, security=LOCAL, capabilities=Capabilities(blocking_approval=True))
    rig = make_rig(tmp_path, [tool_response(*[("files_delete", {"path": n}) for n in names]), text_response("지웠습니다")],
                   approver=gw, workspace_root=ws)
    rig.kernel.handle("old 파일을 지워")
    assert ch.views == [] and trash_count() == 5  # 2F-27: 묶음 삭제 카드 없이 휴지통으로 옮긴다
    assert sorted(p.name for p in ws.iterdir()) == ["recent.txt"]
    denials = [r for r in rig.audit.rows() if r["tool"] == "files_delete" and r["kind"] == "denial"]
    assert not denials


def test_batch_delete_card_rejected_through_the_real_gateway_deletes_nothing(tmp_path):
    ws = tmp_path / "plain"
    ws.mkdir()
    for n in ("a.tmp", "b.tmp"):
        (ws / n).write_text("x\n", encoding="utf-8")

    class Reject(DenyChannel):
        def present_approval(self, view):
            self.views.append(view)
            return ApprovalReply(view.card_id, False, "local")

    gw = Gateway()
    gw.connect("local", Reject(), security=LOCAL, capabilities=Capabilities(blocking_approval=True))
    rig = make_rig(tmp_path, [tool_response(("files_delete", {"path": "a.tmp"}), ("files_delete", {"path": "b.tmp"})),
                              text_response("안 지움")], approver=gw, workspace_root=ws)
    rig.kernel.handle("지워")
    # 2F-27: 거절할 카드가 없으므로 두 파일은 영구 삭제되지 않고 휴지통에 있다(복구 가능)
    assert sorted(p.name for p in ws.iterdir()) == [] and in_trash("a.tmp") and in_trash("b.tmp")


def test_scheduled_run_result_has_no_memory_setting_line(tmp_path, clock):  # noqa: F811
    st = followup.store()
    followup.make(st, tmp_path, sid="s1", approval_scope=["read"])
    status, rec, _ = _run(st, clock, [text_response("정리했습니다")])
    assert status == "completed" and "기억 설정" not in rec["result"] and rec["result"].startswith("정리했습니다")


def test_chat_session_still_tells_when_memory_save_mode_is_not_auto(tmp_path):
    from ohbuba.config import Config
    cfg = Config()
    cfg.raw["memory"]["save_mode"] = "confirm"
    ws = tmp_path / "ws"
    ws.mkdir()
    rig = make_rig(tmp_path, [text_response("네")], workspace_root=ws, config=cfg)
    rig.kernel.handle("안녕")
    assert "기억 설정: 저장 모드가 confirm" in rig.sink.responses[-1].text


def test_slash_memory_from_a_lan_web_device_gets_the_remote_view(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    rig = make_rig(tmp_path, [text_response("x")], workspace_root=ws)
    said = "나는 존댓말 답변을 선호해"
    rig.kernel._memory.save("존댓말 선호 " + "가" * 120, scope="user", evidence=said, observed=False, user_texts=[said])
    local = handle_command("/기억", rig.kernel, rig.observer, "web", user="web-local")
    lan = handle_command("/기억", rig.kernel, rig.observer, "web", user="web-remote")
    assert "가" * 120 in local and "가" * 120 not in lan and "…" in lan
    assert "이 컴퓨터" in handle_command("/기억 모드 off", rig.kernel, rig.observer, "web", user="web-remote")


def test_ack_card_text_says_what_the_confirmation_does_and_does_not_allow():
    assert "files_edit" in ACK_NOTE and "멈추고" in ACK_NOTE and "확인 없이 파일을 고치게" not in ACK_NOTE
from trashcheck import in_trash, trash_count  # noqa: E402
