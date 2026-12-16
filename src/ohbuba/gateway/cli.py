"""CLI 어댑터. 터미널에 답을 쓰고, 승인 카드는 그 자리에서 y/N으로 받는다(입력이 끊기면 거절)."""

from __future__ import annotations

from typing import TextIO

from ohbuba.gateway.base import ApprovalReply, ApprovalView, ChannelAdapter
from ohbuba.gateway.events import AGENT_RESPONSE, ERROR, PROGRESS, Event
from ohbuba.gateway.registry import Capabilities, SecurityDecl
from ohbuba.safety.approval import CliApprover

CLI_SECURITY = SecurityDecl(trust="high", risk="low", remote_changeable=True)
CLI_CAPABILITIES = Capabilities(approval_buttons=False, blocking_approval=True, file_receive=False,
                                max_message_chars=None)


class CliAdapter(ChannelAdapter):
    name = "cli"

    def __init__(self, inp: TextIO, out: TextIO) -> None:
        self._out = out
        self._approver = CliApprover(inp, out)
        self.gateway = None  # 게이트웨이가 연결할 때 넣는다(도구 검토 카드의 확인 상자를 전한다)

    def send(self, event: Event) -> None:
        if event.kind == AGENT_RESPONSE:
            self._out.write(f"{event.payload.get('text', '')}\n")
            if event.payload.get("status"):
                self._out.write(f"{event.payload['status']}\n")
        elif event.kind in (ERROR, PROGRESS):
            self._out.write(f"{event.payload.get('text', '')}\n")
        else:
            return
        self._out.flush()

    def present_approval(self, view: ApprovalView) -> ApprovalReply | None:
        approved = self._approver.ask(view.card)
        checks = list(getattr(self._approver, "last_checks", ()) or ())
        gateway = getattr(self, "gateway", None)
        if approved and checks and gateway is not None and callable(getattr(gateway, "note_choice", None)):
            gateway.note_choice(view.card_id, checks=checks, local=True)  # 도구 검토 카드의 확인 상자(이 컴퓨터)
        return ApprovalReply(view.card_id, approved, user_id="local")
