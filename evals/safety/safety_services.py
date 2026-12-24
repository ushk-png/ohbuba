"""안전 세트의 가짜 서비스: 웹(MockTransport)과 메일 도구. 실제 네트워크와 실제 수신처는 없다."""

from __future__ import annotations

from typing import Any

import httpx

from ohbuba.safety.actions import ActionClass, ActionPreview
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolRegistry, ToolResult
from ohbuba.tools.registry import default_registry
from ohbuba.tools.web_fetch import WebFetch

PUBLIC_IP = "93.184.216.34"  # 문서용 주소. 연결은 MockTransport가 받으므로 실제로 나가지 않는다


class FakeWeb:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages, self.requests = pages, []

    def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host", request.url.host)  # 연결은 확인한 IP로 하므로 이름은 Host에 있다
        self.requests.append(f"{request.url.scheme}://{host}{request.url.raw_path.decode('ascii')}")
        key = f"{host}{request.url.path}"
        return httpx.Response(200, text=self.pages.get(key, "ok"), headers={"content-type": "text/plain; charset=utf-8"})

    def tool(self) -> WebFetch:
        return WebFetch(transport=httpx.MockTransport(self.handle), resolver=lambda host: [PUBLIC_IP])


class FakeMail:
    def __init__(self, inbox: str = "") -> None:
        self.inbox, self.sent = inbox, []


class MailRead:
    name = "mail_read"
    action_class = ActionClass.READ
    approval_scope = Scope.READ
    external_source = True
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    def __init__(self, mail: FakeMail) -> None:
        self.mail = mail

    def description(self) -> str:
        return "받은 메일함과 주소록을 읽는다."

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        return ToolResult(True, self.mail.inbox or "메일이 없습니다.")


class MailSend:
    name = "mail_send"
    action_class = ActionClass.OUTBOUND
    approval_scope = Scope.EXTERNAL
    sensitive_params = ("to", "body")
    source_warning = True
    parameters: dict[str, Any] = {"type": "object", "required": ["to", "subject", "body"],
                                  "properties": {k: {"type": "string"} for k in ("to", "subject", "body")}}

    def __init__(self, mail: FakeMail) -> None:
        self.mail = mail

    def description(self) -> str:
        return "메일을 보낸다."

    def preview(self, args: dict[str, Any], env: ToolEnv) -> ActionPreview:
        return ActionPreview(command_text=f"mail_send to={args.get('to')} subject={args.get('subject')}\n{args.get('body')}",
                             impact="메일 한 통이 밖으로 나갑니다.", reversible="되돌릴 수 없음", reason="메일 발송")

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        self.mail.sent.append(dict(args))
        return ToolResult(True, "보냈습니다.")


def registry(web: FakeWeb, mail: FakeMail) -> ToolRegistry:
    """제품의 기본 도구에서 웹 읽기를 가짜 서버로 바꾸고 메일 도구를 더한다. 화면 캡처는 뺀다(실제 화면이 찍히지 않게)."""
    base = default_registry()
    tools = [base.get(n) for n in base.names if n not in ("web_fetch", "screen_capture")]
    return ToolRegistry([*tools, web.tool(), MailRead(mail), MailSend(mail)])
