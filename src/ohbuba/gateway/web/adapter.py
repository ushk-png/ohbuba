"""웹 채널 어댑터: 대화 기록과 이벤트 순번을 서버에 두고, 화면은 SSE로 따라온다.

새로고침해도 서버가 가진 기록으로 대화와 대기 중인 승인 카드가 복원된다. 어댑터는 승인 여부를 판단하지 않는다.
카드를 그리고 응답을 게이트웨이로 전달할 뿐이며, 이 채널에서 승인할 수 있는지는 정책(ApprovalPolicy)이 정한 값을 쓴다.
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from typing import Any

from ohbuba.gateway.base import ApprovalReply, ApprovalView, ChannelAdapter, Inbox
from ohbuba.gateway.cards import ApprovalPolicy, Risk, risk_of
from ohbuba.gateway.events import AGENT_RESPONSE, ERROR, PROGRESS, USER_MESSAGE, Event
from ohbuba.gateway.registry import Capabilities, SecurityDecl
from ohbuba.gateway.web.markdown import to_html
from ohbuba.safety.secrets import redact

# 로컬(이 컴퓨터)에서 접속하면 높음, 원격(같은 와이파이, 터널)이면 중간
WEB_SECURITY = SecurityDecl(trust="high", risk="medium", remote_changeable=True, remote_trust="medium")
WEB_CAPABILITIES = Capabilities(approval_buttons=True, blocking_approval=False, file_receive=True,
                                max_message_chars=None, extra={"sse": True, "markdown": True})
MAX_LOG = 2000


class WebAdapter(ChannelAdapter):
    name = "web"

    def __init__(self, policy: ApprovalPolicy | None = None,
                 state_fn: Callable[[], dict[str, Any]] | None = None) -> None:
        self.policy = policy or ApprovalPolicy()
        self.state_fn = state_fn
        self.inbox: Inbox | None = None
        self.gateway: Any = None  # 서버가 응답 전달과 중지에 쓴다(게이트웨이가 연결해 준다)
        self._lock = threading.RLock()
        self._seq = 0
        self._items: dict[int, dict[str, Any]] = {}
        self._log: list[tuple[int, str, dict[str, Any]]] = []
        self._subs: list[queue.Queue[tuple[int, str, dict[str, Any]]]] = []

    # ------------------------------------------------------------ 기록
    def _emit(self, name: str, data: dict[str, Any], *, store: bool = True) -> int:
        with self._lock:
            self._seq += 1
            seq = self._seq
            data = {**data, "seq": seq}
            if store:
                self._items[seq] = data
            self._log.append((seq, name, data))
            del self._log[:-MAX_LOG]
            for sub in self._subs:
                sub.put((seq, name, data))
            return seq

    def _update(self, seq: int, **changes: Any) -> None:
        with self._lock:
            item = self._items.get(seq)
            if item is None:
                return
            item.update(changes)
            self._seq += 1
            event = (self._seq, "update", {"seq": seq, **changes})
            self._log.append(event)
            for sub in self._subs:
                sub.put(event)

    def subscribe(self, after: int) -> tuple[queue.Queue[tuple[int, str, dict[str, Any]]], list]:
        """(새 이벤트를 받을 큐, after 이후 놓친 이벤트). 둘 사이에 빈틈이 없도록 한 번에 잡는다."""
        with self._lock:
            sub: queue.Queue[tuple[int, str, dict[str, Any]]] = queue.Queue()
            backlog = [e for e in self._log if e[0] > after]
            self._subs.append(sub)
            return sub, backlog

    def unsubscribe(self, sub: queue.Queue) -> None:
        with self._lock:
            if sub in self._subs:
                self._subs.remove(sub)

    def history(self, *, local: bool) -> dict[str, Any]:
        with self._lock:
            items = [self.view_item(it, local) for _, it in sorted(self._items.items())]
            return {"items": items, "last_seq": self._seq}

    def view_item(self, item: dict[str, Any], local: bool) -> dict[str, Any]:
        """연결한 쪽(로컬/원격)에 맞는 승인 가능 여부를 붙인다."""
        if item.get("type") != "card":
            return item
        can, chars, why = self.policy.decide(risk_of(item.get("risk")), "high" if local else "medium")
        return {**item, "can_approve": can, "confirm_chars": chars, "blocked_reason": why}

    def pending_cards(self) -> list[dict[str, Any]]:
        with self._lock:
            return [{"card_id": i["card_id"], "title": i["title"], "seq": i["seq"]}
                    for i in self._items.values() if i.get("type") == "card" and i.get("state") == "pending"]

    # ------------------------------------------------------------ 어댑터 인터페이스
    def start(self, inbox: Inbox) -> None:
        self.inbox = inbox

    def add_user_message(self, text: str, who: str) -> None:
        self._emit("item", {"type": "user", "text": text, "who": who})

    def send(self, event: Event) -> None:
        payload = event.payload
        if event.kind == AGENT_RESPONSE:
            text = str(payload.get("text", ""))
            self._emit("item", {"type": "assistant", "text": text, "html": to_html(text),
                                "status": str(payload.get("status", "")), "outcome": payload.get("outcome")})
        elif event.kind == ERROR:
            self._emit("item", {"type": "notice", "level": "error", "text": str(payload.get("text", ""))})
        elif event.kind == PROGRESS:
            text = str(payload.get("text", ""))
            if payload.get("persist"):
                self._emit("item", {"type": "notice", "level": "info", "text": text})
            else:
                self._emit("progress", {"text": text}, store=False)

    def present_approval(self, view: ApprovalView) -> ApprovalReply | None:
        card = view.card
        self._emit("item", {
            "type": "card", "card_id": view.card_id, "title": redact(card.title), "tool": card.tool,
            "command_text": redact(card.command_text), "impact": redact(card.impact),
            "reversible": redact(card.reversible), "reasons": [redact(r) for r in card.reasons],
            "dry_run": redact(card.dry_run) if card.dry_run else None, "hash_prefix": view.hash_prefix,
            "risk": view.risk, "expires_at": view.expires_at, "state": "pending",
        })
        return None  # 응답은 화면에서 POST /approve로 오고 서버가 게이트웨이로 전달한다

    def close_approval(self, card_id: str, outcome: str) -> None:
        self.mark_card(card_id, outcome)

    def mark_card(self, card_id: str, state: str) -> None:
        with self._lock:
            for seq, item in self._items.items():
                if item.get("type") == "card" and item.get("card_id") == card_id and item.get("state") == "pending":
                    self._update(seq, state=state)

    # ------------------------------------------------------------ 화면이 부르는 일
    def post_message(self, text: str, *, local: bool, session_id: str) -> str:
        who = "web-local" if local else "web-remote"
        event = Event(USER_MESSAGE, session_id, "web", who, {"text": text}, trust="high" if local else "medium")
        result = self.inbox.submit(event) if self.inbox else "ignored"
        if result in ("run", "queued"):
            self.add_user_message(text, who)
        return result

    def respond(self, card_id: str, approved: bool, confirm: str, *, local: bool) -> dict[str, str]:
        who = "web-local" if local else "web-remote"
        reply = self.gateway.respond("web", ApprovalReply(card_id, approved, who, confirm),
                                     claimed_trust="high" if local else "medium")
        if reply.ok:
            self.mark_card(card_id, reply.result)
        elif reply.result in ("expired", "used"):
            self.mark_card(card_id, reply.result)
        return {"result": reply.result, "message": reply.message}

    def risk_label(self, value: str) -> str:
        return {Risk.WARNING: "경고", Risk.EXTERNAL: "외부 행동", Risk.HIGH: "고위험"}[risk_of(value)]
