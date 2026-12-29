"""웹 채널 어댑터: 대화 기록과 이벤트 순번을 서버에 두고, 화면은 SSE로 따라온다.

새로고침해도 서버가 가진 기록으로 대화와 대기 중인 승인 카드가 복원된다. 어댑터는 승인 여부를 판단하지 않는다.
카드를 그리고 응답을 게이트웨이로 전달할 뿐이며, 이 채널에서 승인할 수 있는지는 정책(ApprovalPolicy)이 정한 값을 쓴다.
"""

from __future__ import annotations

import queue
import re
import secrets
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ohbuba.attachments.names import clean_name
from ohbuba.attachments.store import Limits
from ohbuba.gateway.base import ApprovalReply, ApprovalView, ChannelAdapter, Inbox
from ohbuba.gateway.cards import ApprovalPolicy, Risk, risk_of
from ohbuba.gateway.events import AGENT_RESPONSE, ERROR, PROGRESS, USER_MESSAGE, Attachment, Event
from ohbuba.gateway.registry import Capabilities, SecurityDecl
from ohbuba.gateway.web.markdown import to_html
from ohbuba.kernel.exit import AUTO_SUMMARY_TITLE
from ohbuba.safety.secrets import redact

# 로컬(이 컴퓨터)에서 접속하면 높음, 원격(같은 와이파이, 터널)이면 중간
WEB_SECURITY = SecurityDecl(trust="high", risk="medium", remote_changeable=True, remote_trust="medium")
WEB_CAPABILITIES = Capabilities(approval_buttons=True, blocking_approval=False, file_receive=True,
                                max_message_chars=None, extra={"sse": True, "markdown": True})
MAX_LOG = 2000
MAX_ITEMS = 2000  # 화면 항목 상한. 넘으면 가장 오래된 항목부터 버린다(기다리는 승인 카드는 남긴다)


class WebAdapter(ChannelAdapter):
    name = "web"

    def __init__(self, policy: ApprovalPolicy | None = None,
                 state_fn: Callable[[], dict[str, Any]] | None = None) -> None:
        self.policy = policy or ApprovalPolicy()
        self.state_fn = state_fn
        self.model_fn: Callable[[str, dict[str, Any], bool], tuple[int, dict[str, Any]]] | None = None  # 모델·추론 강도 선택(run.py)
        self.provider_fn: Callable[[str, dict[str, Any], bool], tuple[int, dict[str, Any]]] | None = None  # 공급자 고르기
        self.approvals_fn: Callable[[str, dict[str, Any], bool], tuple[int, dict[str, Any]]] | None = None  # 승인 규칙·기록 화면(run.py)
        self.memory_fn: Callable[[dict[str, Any], bool], dict[str, Any]] | None = None  # 웹 '기억' 탭(run.py가 연결)
        self.history_fn: Callable[[str, dict[str, Any], bool], tuple[int, dict[str, Any]]] | None = None  # 대화 기록 사이드바(Rev 2.12)
        self.workbench_fn: Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]] | None = None  # 작업대(Rev 2.39)
        self.skills_fn: Callable[[str, dict[str, Any], bool], tuple[int, dict[str, Any]]] | None = None  # 설정의 '스킬' 묶음(2-E)
        self.tools_fn: Callable[[str, dict[str, Any], bool], tuple[int, dict[str, Any]]] | None = None  # '스킬과 도구'의 도구 목록
        self.apps_fn: Callable[[bool], dict[str, Any]] | None = None  # 사이드바 '연결된 도구'의 외부 앱 목록(읽기)
        self.apps_write_fn: Callable[[str, dict[str, Any], bool], tuple[int, dict[str, Any]]] | None = None  # 설정의 외부 앱 단추
        self.intent_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None  # 이해 기록 유형·합치기·빼기
        self.prohibit_undo_fn: Callable[[str], dict[str, Any]] | None = None  # 금지 파일 [되돌리기]
        self.rating_fn: Callable[[dict[str, Any]], tuple[int, dict[str, Any]]] | None = None  # 항목별 평가(4단계)
        self.type_stats_fn: Callable[[], dict[str, Any]] | None = None  # 유형별 화면(4단계)
        self.stopcard_fn: Callable[[str, str], dict[str, Any]] | None = None  # 멈춤 제안 카드 단추(2F-50 PR-2): (카드 번호, 동작)
        self._stop_seq: dict[str, int] = {}
        self._move_seq: dict[str, int] = {}
        self.single_card_mode: bool = True
        self.notice_fn: Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]] | None = None  # 알림 표시·집계(run.py)
        self.improve_fn: Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]] | None = None  # 감독관 개선 후보·장부(run.py)
        self.compare_fn: Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]] | None = None  # 방법 비교(run.py)
        self._notice_seq: dict[int, int] = {}  # 알림 번호 → 화면 항목 번호
        self.connected_fn: Callable[[bool], dict[str, Any]] | None = None  # 사이드바 '연결된 도구' 전체 목록(읽기, 2F-10B)
        self.schedule_fn: Callable[[dict[str, Any], bool], tuple[int, dict[str, Any]]] | None = None  # 웹 '예약' 탭(2B-5)
        self.result_files: list[dict[str, str]] = []  # 마지막 실행이 만든 파일: {"path", "kind"}(kernel.exit.Response.files)
        self.files_fn: Callable[[], list[dict[str, Any]]] | None = None  # 결과 파일 목록(Rev 1.4 B3)
        self.file_read_fn: Callable[[str], tuple[str, bytes] | None] | None = None
        self.files_zip_fn: Callable[[], bytes | None] | None = None
        self.runinfo_fn: Callable[[], dict[str, Any]] | None = None  # 설정의 읽기 전용 '실행 정보' 카드(2F-5 E4)
        self.attach_limits = Limits()
        self._staged: dict[str, Attachment] = {}
        self._stage_dir: Path | None = None
        self.inbox: Inbox | None = None
        self.gateway: Any = None  # 서버가 응답 전달과 중지에 쓴다(게이트웨이가 연결해 준다)
        self.viewed_fn: Callable[[], str] | None = None  # 화면이 보는 대화(없으면 게이트웨이의 활성 대화, 2F-54 PR 4)
        self._lock = threading.RLock()
        # 이벤트 번호는 시작 시각(마이크로초)에서 센다. 다시 시작한 서버의 번호가 이전 서버가 쓴 번호보다 항상 커서,
        # 새로 고치지 않은 탭(번호가 이미 있는 항목은 다시 그리지 않는다)도 재시작 뒤의 새 항목을 받는다(2F-1 A5)
        self._seq = int(time.time() * 1_000_000)
        self._items: dict[int, dict[str, Any]] = {}
        self._early_verify: dict[int, dict[str, Any]] = {}  # 답보다 먼저 온 검토 결과(run_id)
        self._log: list[tuple[int, str, dict[str, Any]]] = []
        self._subs: list[queue.Queue[tuple[int, str, dict[str, Any]]]] = []

    # ------------------------------------------------------------ 기록
    def reset_view(self, note: str = "", *, multi: bool = False) -> None:
        """대화를 바꿀 때 화면의 대화를 비운다(저장된 기록은 그대로). 승인을 기다리는 카드는 남긴다: 동시 대화에서는 다른 대화가
        아직 그 답을 기다린다. multi면 화면이 앞 대화의 진행 표시도 지운다."""
        with self._lock:
            waiting = [it for _, it in sorted(self._items.items())
                       if it.get("type") == "card" and it.get("state") == "pending"]
            self._items.clear()
            self._log.clear()
            self.result_files = []  # 이전 대화의 결과 파일은 새 화면에 남기지 않는다
        self._emit("reset", {"multi": True} if multi else {}, store=False)
        for card in waiting:
            self._emit("item", {k: v for k, v in card.items() if k != "seq"})
        if note:
            self._emit("item", {"type": "notice", "level": "info", "text": note})

    def _emit(self, name: str, data: dict[str, Any], *, store: bool = True) -> int:
        with self._lock:
            self._seq += 1
            seq = self._seq
            data = {**data, "seq": seq}
            if store:
                self._items[seq] = data
                if len(self._items) > MAX_ITEMS:
                    old = next((s for s, it in self._items.items()
                                if not (it.get("type") == "card" and it.get("state") == "pending")), None)
                    if old is not None:
                        del self._items[old]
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

    def has_viewer(self) -> bool:
        """브라우저가 열려 있어 카드를 볼 사람이 있는가(이벤트 구독이 하나라도 있으면)."""
        with self._lock:
            return bool(self._subs)

    def unsubscribe(self, sub: queue.Queue) -> None:
        with self._lock:
            if sub in self._subs:
                self._subs.remove(sub)

    def history(self, *, local: bool) -> dict[str, Any]:
        with self._lock:
            items = [self.view_item(it, local) for _, it in sorted(self._items.items())]
            return {"items": items, "last_seq": self._seq}

    def view_item(self, item: dict[str, Any], local: bool) -> dict[str, Any]:
        """연결한 쪽(로컬/원격)에 맞는 승인 가능 여부와 기다리는 카드 수를 붙인다."""
        if item.get("type") != "card":
            return item
        can, chars, why = self.policy.decide(risk_of(item.get("risk")), "high" if local else "medium",
                                             user_tool=bool(item.get("user_tool")))
        waiting = 0
        queued = False
        if item.get("state") == "pending":
            pending = self.pending_cards()
            waiting = max(0, len(pending) - 1)
            if self.single_card_mode and pending and pending[0]["card_id"] != item.get("card_id"):
                queued = True
        return {**item, "can_approve": can, "confirm_chars": chars, "blocked_reason": why,
                "waiting_cards": waiting, "card_queued": queued}

    def pending_cards(self) -> list[dict[str, Any]]:
        with self._lock:
            return [{"card_id": i["card_id"], "title": i["title"], "seq": i["seq"]}
                    for i in self._items.values() if i.get("type") == "card" and i.get("state") == "pending"]

    def pending_conversations(self) -> set[str]:
        """승인을 기다리는 카드가 있는 대화 번호들."""
        with self._lock:
            return {str(i.get("conversation_id") or "") for i in self._items.values()
                    if i.get("type") == "card" and i.get("state") == "pending"}

    # ------------------------------------------------------------ 어댑터 인터페이스
    def start(self, inbox: Inbox) -> None:
        self.inbox = inbox

    def show_stop_card(self, card: dict[str, Any]) -> None:
        """멈춤 제안 카드를 대화에 한 번 보인다(코드가 만든 카드만 받는다)."""
        self._stop_seq[card["card_id"]] = self._emit("item", card)

    def show_move_batch(self, batch: dict[str, Any]) -> None:
        """파일 이동 목록과 [중지]·[전체 되돌리기] 카드를 대화에 보인다(5단계 다)."""
        bid = str(batch.get("batch_id", ""))
        item = {"type": "move_batch", **batch}
        if bid and bid in self._move_seq:
            self._update(self._move_seq[bid], **item)
        else:
            seq = self._emit("item", item)
            if bid:
                self._move_seq[bid] = seq

    def update_move_batch(self, batch: dict[str, Any]) -> None:
        bid = str(batch.get("batch_id", ""))
        seq = self._move_seq.get(bid)
        if seq is not None:
            self._update(seq, **batch)

    def update_stop_card(self, card_id: str, **changes: Any) -> None:
        seq = self._stop_seq.get(card_id)
        if seq is not None:
            self._update(seq, **changes)

    def update_notice_card(self, notice_id: int, mark: str) -> None:
        seq = self._notice_seq.get(notice_id)
        if seq is not None:
            self._update(seq, mark=mark)

    def update_verify(self, run_id: int, lines: list[str], reinforce: bool) -> None:
        """답 아래 "검증 중"을 결과로 바꾼다. 답보다 결과가 먼저 오면 답을 낼 때 붙인다."""
        verify = {"lines": [redact(x) for x in lines], "reinforce": reinforce}
        with self._lock:
            seq = next((s for s, i in self._items.items() if (i.get("footer") or {}).get("run_id") == run_id
                        and i.get("type") == "assistant"), None)
            if seq is None:
                self._early_verify[run_id] = verify
        if seq is not None:
            self._update(seq, verify=verify)

    def add_user_message(self, text: str, who: str) -> None:
        self._emit("item", {"type": "user", "text": text, "who": who})

    def _take_verify(self, footer: Any) -> dict[str, Any]:
        with self._lock:
            found = self._early_verify.pop(footer.get("run_id"), None) if isinstance(footer, dict) else None
        return {"verify": found} if found else {}

    def take_steps(self) -> list[str]:
        gw = self.gateway
        steps = [str(s.get("text", "")) for s in getattr(gw, "progress_steps", [])] if gw is not None else []
        return steps

    def send(self, event: Event) -> None:
        payload = event.payload
        if event.kind == AGENT_RESPONSE:
            text = str(payload.get("text", ""))
            if "files" in payload:  # 이번 실행의 결과 파일(마지막 조각에만 실린다). 새 실행이 시작되면 비워진다
                self.result_files = [dict(f) for f in payload["files"] if isinstance(f, dict)]
            body, notes = split_memory_notes(text)
            body, summary = split_auto_summary(body)
            self._emit("item", {"type": "assistant", "text": body, "html": to_html(body), "auto_summary": summary,
                                "status": str(payload.get("status", "")), "outcome": payload.get("outcome"),
                                "memory_notes": notes, "steps": self.take_steps(),
                                "part": int(payload.get("part") or 1),
                                **({"footer": payload["footer"]} if isinstance(payload.get("footer"), dict) else {}),
                                **self._take_verify(payload.get("footer"))})
        elif event.kind == ERROR:
            self._emit("item", {"type": "notice", "level": "error", "text": str(payload.get("text", ""))})
        elif event.kind == PROGRESS:
            text = str(payload.get("text", ""))
            cid, viewed = payload.get("conversation_id"), self.viewed_conversation()
            if cid and viewed and cid != viewed:
                return  # 다른 대화의 진행은 보고 있는 대화의 본문에 섞이지 않는다(목록의 "실행 중"으로만 보인다)
            if payload.get("notice_card"):
                card = payload["notice_card"]
                self._notice_seq[card["notice_id"]] = self._emit("item", {
                    "type": "noticecard", "notice_id": card["notice_id"], "kind": card["kind"],
                    "text": redact(card["text"]), "buttons": list(card["buttons"]), "mark": ""})
            elif payload.get("work"):
                self._emit("item", {"type": "work", "text": text})
            elif payload.get("ack"):  # 작업 전 "이렇게 이해했고 이렇게 하겠습니다" 한 문장(모델이 쓴 문장)
                self._emit("item", {"type": "assistant", "text": text, "html": to_html(text), "status": "",
                                    "outcome": "ack", "memory_notes": [], "steps": [], "part": 1})
            elif payload.get("persist"):
                item = {"type": "notice", "level": "info", "text": text}
                undo = payload.get("undo")
                if isinstance(undo, str) and undo.startswith("/"):
                    item["undo"] = undo[:300]  # 되돌리는 슬래시 한 줄(화면의 [되돌리기] 버튼이 그대로 보낸다)
                self._emit("item", item)
            else:
                self._emit("progress", {"text": text}, store=False)

    def viewed_conversation(self) -> str:
        """지금 화면이 보여 주는 대화. 웹 화면은 활성 대화를 보여 준다."""
        fn = self.viewed_fn if self.viewed_fn is not None else getattr(self.gateway, "conversation_fn", None)
        return str(fn() or "") if callable(fn) else ""

    def present_approval(self, view: ApprovalView) -> ApprovalReply | None:
        card = view.card
        self._emit("item", {**({"conversation_label": view.conversation_label} if view.conversation_label else {}),
                            **({"conversation_id": view.conversation_id} if view.conversation_id else {}),
            "type": "card", "card_id": view.card_id, "title": redact(card.title), "tool": card.tool,
            "command_text": redact(card.command_text), "impact": redact(card.impact),
            "reversible": redact(card.reversible), "reasons": [redact(r) for r in card.reasons],
            "dry_run": redact(card.dry_run) if card.dry_run else None, "hash_prefix": view.hash_prefix,
            "risk": view.risk, "expires_at": view.expires_at, "state": "pending",
            "user_tool": bool(getattr(card, "user_tool", False)),
            "alt": redact(card.alt) if getattr(card, "alt", None) else None,
            "ok_label": card.ok_label, "no_label": card.no_label,
            "risk_text": redact(card.risk_text), "plain": redact(getattr(card, "plain", "") or ""), "model_note": redact(card.model_note) if card.model_note else None,
            "mismatch": redact(card.mismatch) if card.mismatch else None, "diff": [redact(d) for d in card.diff],
            "diff_more": card.diff_more, "redacted": bool(card.redacted),
            "origin_text": redact(card.origin_text) if card.origin_text else "",
            "items": [{"label": redact(str(i.get("label", ""))), "preview": redact(str(i.get("preview", "")))[:2000]}
                      for i in (card.items or [])][:100],
            "remember_scopes": list(card.remember_scopes or ()),
            "skill_review": _skill_review_payload(card.skill_review) if getattr(card, "skill_review", None) else None,
            "knowhow": {k: redact(v) for k, v in card.knowhow.items()} if getattr(card, "knowhow", None) else None,
            "plan_grant": dict(card.plan_grant) if isinstance(getattr(card, "plan_grant", None), dict) else None,
        })
        return None  # 응답은 화면에서 POST /approve로 오고 서버가 게이트웨이로 전달한다

    def alert_approval(self, card_id: str) -> None:
        """답 없는 카드에 알림 표시를 붙인다. 화면이 소리·제목·브라우저 알림을 낸다."""
        with self._lock:
            for seq, item in self._items.items():
                if item.get("type") == "card" and item.get("card_id") == card_id and item.get("state") == "pending":
                    self._update(seq, alerted=True)

    def close_approval(self, card_id: str, outcome: str) -> None:
        self.mark_card(card_id, outcome)

    def mark_card(self, card_id: str, state: str) -> None:
        with self._lock:
            for seq, item in self._items.items():
                if item.get("type") == "card" and item.get("card_id") == card_id and item.get("state") == "pending":
                    self._update(seq, state=state)

    def close_pending_cards(self, state: str = "stopped", conversation_id: str | None = None) -> None:
        """중지하면 열려 있던 승인 카드는 더 쓸 수 없다. 화면을 다시 열어도 버튼이 살아나지 않게 닫는다.
        conversation_id가 있으면 그 대화의 카드만 닫는다(2F-54 PR 4: 다른 대화의 카드는 그대로)."""
        with self._lock:
            for seq, item in self._items.items():
                if conversation_id and item.get("conversation_id") not in (None, "", conversation_id):
                    continue
                if item.get("type") == "card" and item.get("state") == "pending":
                    self._update(seq, state=state)

    # ------------------------------------------------------------ 화면이 부르는 일
    # ------------------------------------------------------------ 첨부(올린 파일은 보내기 전까지 임시 폴더에 둔다)
    def stage_path(self) -> Path:
        """올린 파일을 받을 새 임시 파일 경로(소유자 전용 폴더 안, 무작위 이름)."""
        with self._lock:
            if self._stage_dir is None:
                self._stage_dir = Path(tempfile.mkdtemp(prefix="ohbuba-web-"))
            return self._stage_dir / secrets.token_hex(8)

    def stage(self, name: str, path: Path, size: int) -> dict[str, Any] | None:
        """올린 파일을 등록한다. 한꺼번에 쌓아 둘 수 있는 수를 넘으면 None."""
        with self._lock:
            if len(self._staged) >= self.attach_limits.max_files * 4:
                return None
            token = secrets.token_urlsafe(12)
            shown = clean_name(name)
            self._staged[token] = Attachment(shown, "image" if shown.rsplit(".", 1)[-1].lower() in
                                             ("png", "jpg", "jpeg", "webp", "gif") else "document", size, str(path))
            return {"id": token, "name": shown, "size": size}

    def unstage(self, token: str) -> None:
        with self._lock:
            att = self._staged.pop(token, None)
        if att is not None and att.path:
            Path(att.path).unlink(missing_ok=True)

    def take(self, tokens: list[str]) -> list[Attachment]:
        with self._lock:
            return [att for t in tokens if (att := self._staged.pop(t, None)) is not None]

    def cleanup_stage(self) -> None:
        with self._lock:
            d, self._stage_dir, self._staged = self._stage_dir, None, {}
        if d is not None:
            for f in d.glob("*"):
                f.unlink(missing_ok=True)
            try:
                d.rmdir()
            except OSError:
                pass

    def post_message(self, text: str, *, local: bool, session_id: str, attachments: list[Attachment] | None = None,
                     when: str = "now") -> str:
        who = "web-local" if local else "web-remote"
        payload: dict[str, Any] = {"text": text, "when": "after" if when == "after" else "now"}
        if attachments:
            payload["attachments"] = tuple(attachments)
        event = Event(USER_MESSAGE, session_id, "web", who, payload, trust="high" if local else "medium")
        result = self.inbox.submit(event) if self.inbox else "ignored"
        if result in ("run", "queued", "midrun"):
            if result == "run":
                self.result_files = []  # 새 실행이 시작되면 앞 실행의 파일 목록은 내려놓는다
            shown = text + ("\n" if text and attachments else "") + " ".join(f"📎 {a.name}" for a in attachments or [])
            self.add_user_message(shown, who)
        else:
            for a in attachments or []:  # 받지 못한 메시지의 첨부는 지운다
                if a.path:
                    Path(a.path).unlink(missing_ok=True)
        return result

    def respond(self, card_id: str, approved: bool, confirm: str, *, local: bool, choice: str = "",
                reason: str = "") -> dict[str, str]:
        who = "web-local" if local else "web-remote"
        reply = self.gateway.respond("web", ApprovalReply(card_id, approved, who, confirm, choice, reason),
                                     claimed_trust="high" if local else "medium")
        if reply.ok:
            self.mark_card(card_id, reply.result)
        elif reply.result in ("expired", "used"):
            self.mark_card(card_id, reply.result)
        return {"result": reply.result, "message": reply.message}

    def risk_label(self, value: str) -> str:
        return {Risk.WARNING: "경고", Risk.EXTERNAL: "외부 행동", Risk.HIGH: "고위험", Risk.LOCAL: "로컬 검토"}[risk_of(value)]


_MEMORY_PREFIXES = ("기억 저장:", "기억 수정:", "기억 삭제:", "기억 설정")


def split_memory_notes(text: str) -> tuple[str, list[dict[str, str]]]:
    """답 끝에 붙은 기억 알림 줄을 떼어 한 줄 표시로 바꾼다(웹에서만)."""
    lines = text.rstrip().split("\n")
    notes: list[dict[str, str]] = []
    while lines and (lines[-1].startswith(_MEMORY_PREFIXES) or (notes and not lines[-1].strip())):
        line = lines.pop()
        if not line.strip():
            continue
        if line.startswith("기억 저장:"):
            label = "기억 저장됨"
        elif line.startswith("기억 수정:"):
            label = "기억 수정됨"
        elif line.startswith("기억 삭제:"):
            label = "기억 삭제됨"
        else:
            label = "기억 설정 바뀜"
        notes.insert(0, {"label": label, "detail": line, "undo": line.startswith(("기억 저장:", "기억 수정:", "기억 삭제:"))})
    if not notes:
        return text, []
    return "\n".join(lines).rstrip(), notes


_RESTORE_CMD = re.compile(r"`(/휴지통 복원 [0-9a-f]+)`")
_TOP_KINDS = ("푸시(약한 꼬리표)", "건너뜀")  # 접혀 있어도 보이는 줄(A2 6.5)


def split_auto_summary(text: str) -> tuple[str, list[dict[str, Any]]]:
    """A2 6.5: 답 아래의 자동 처리 요약 표를 떼어 화면의 접힌 표(줄마다 종류·내용·복구 명령)로 바꾼다(웹에서만)."""
    start = text.find(AUTO_SUMMARY_TITLE)
    if start == -1:
        return text, []
    end = text.find("\n\n", start)
    block = text[start:] if end == -1 else text[start:end]
    rows: list[dict[str, Any]] = []
    for line in block.splitlines()[1:]:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 2 or cells[0] in ("종류", "---"):
            continue
        found = _RESTORE_CMD.search(cells[1])
        rows.append({"kind": cells[0], "text": _RESTORE_CMD.sub("", cells[1]).replace(" → ", "").strip(),
                     "restore": found.group(1) if found else "", "top": cells[0] in _TOP_KINDS})
    rest = (text[:start] + ("" if end == -1 else text[end + 2:])).rstrip()
    return rest, rows


def _redact_tree(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {redact(str(k)): _redact_tree(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_tree(v) for v in value]
    return value


def _skill_review_payload(review: dict[str, Any]) -> dict[str, Any]:
    """스킬·도구 검토 카드(2-E): 화면이 그리는 요약·힌트 띠·전문. 글은 모두(안쪽 목록·사전까지) 비밀 가리기를 거친다."""
    return {key: _redact_tree(value) for key, value in review.items()}
