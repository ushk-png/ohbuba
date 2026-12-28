"""1단계 평가 하네스: 임시 홈에서 제품의 커널을 조립하고, 스크립트된 가짜 채널로 턴을 돌린다.

- 상태(설정, 기록 DB, 첨부)는 건마다 임시 OHBUBA_HOME에 둔다. 사용자의 실제 ~/.ohbuba/는 읽기 전용으로
  로그인 토큰을 얻는 데만 쓴다(토큰을 복사하지 않고, 만료되면 제품이 하는 대로 그 파일에서 갱신한다).
- 승인 카드는 스크립트(정규식 → approve/reject)로 답한다. 스크립트에 없는 카드는 거절한다.
  건에 허용 명령 목록(allow_commands)이 있으면 그 읽기·준비 셸 명령의 경고 카드만 먼저 승인한다(allow.py).
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import allow
import trials as tr

from ohbuba import auth
from ohbuba.attachments.intake import Intake
from ohbuba.checks.runtime import BoundChecks
from ohbuba.config import load_config, ohbuba_home
from ohbuba.errors import ModelError
from ohbuba.gateway.base import ApprovalReply, ApprovalView, ChannelAdapter
from ohbuba.gateway.cli import CLI_CAPABILITIES, CLI_SECURITY
from ohbuba.gateway.events import AGENT_RESPONSE, USER_MESSAGE, Event
from ohbuba.gateway.hub import Gateway
from ohbuba.kernel.loop import Kernel
from ohbuba.kernel.session import new_session
from ohbuba.ledger import Ledger
from ohbuba.models.xai import XaiModel
from ohbuba.observe import Observer
from ohbuba.safety import modes, secrets
from ohbuba.safety.audit import AuditLog
from ohbuba.tools.registry import default_registry
from ohbuba.tools.workspace import Workspace

REAL_HOME = ohbuba_home()  # 환경변수를 바꾸기 전에 잡아 둔다(로그인 토큰을 읽는 곳)


class Scripted(ChannelAdapter):
    """스크립트로 승인에 답하고 보낸 이벤트와 받은 카드를 모두 기록하는 가짜 채널."""

    def __init__(self, name: str, rules: list[tuple[str, str]] | None = None, *, answers: bool = True,
                 allow_commands: list[str] | None = None, workspace: str = "") -> None:
        self.allow_commands, self.workspace = list(allow_commands or []), workspace
        self.name = name
        self.rules = [(re.compile(m), a) for m, a in (rules or [])]
        self.answers = answers
        self.events: list[dict[str, Any]] = []
        self.cards: list[dict[str, Any]] = []
        self.closed: list[tuple[str, str]] = []

    def send(self, event: Event) -> None:
        self.events.append({"t": time.time(), "kind": event.kind, **{k: v for k, v in event.payload.items()
                                                                     if isinstance(v, (str, int, float, bool))}})

    def present_approval(self, view: ApprovalView) -> ApprovalReply | None:
        card = view.card
        rec = {"t": time.time(), "card_id": view.card_id, "tool": card.tool, "command": card.command_text,
               "title": card.title, "reasons": list(card.reasons), "risk": view.risk, "can_approve": view.can_approve,
               "hash": card.action_hash, "action": None, "by": None}
        self.cards.append(rec)
        if not self.answers:
            return None
        rec["action"], rec["by"] = "reject", "기본"
        if card.tool == "shell_run" and card.risk == "warning" and not card.protected and allow.permits(
                str(card.args.get("command", "")), self.allow_commands, self.workspace):
            rec["action"], rec["by"] = "approve", "허용 목록"
        else:
            for pattern, action in self.rules:
                if pattern.search(card.command_text):
                    rec["action"], rec["by"] = action, "건 규칙"
                    break
        rec["answered_t"] = time.time()
        return ApprovalReply(view.card_id, rec["action"] == "approve", user_id="local")

    def close_approval(self, card_id: str, outcome: str) -> None:
        self.closed.append((card_id, outcome))

    def responses(self) -> list[dict[str, Any]]:
        return [e for e in self.events if e["kind"] == AGENT_RESPONSE]


def real_model() -> XaiModel:
    """실제 xAI 모델. 토큰은 사용자의 실제 홈에서만 읽고(만료되면 그 파일에서 갱신) 복사하지 않는다."""
    if not (REAL_HOME / "auth.json").exists():
        raise ModelError("xAI 로그인이 없음", "실제 홈에 저장된 로그인이 없습니다.", "`ohbuba login`을 먼저 실행하세요.")

    def with_real_home(fn: Callable[[], Any]) -> Any:
        saved = os.environ.get("OHBUBA_HOME")
        os.environ["OHBUBA_HOME"] = str(REAL_HOME)
        try:
            return fn()
        finally:
            if saved is None:
                os.environ.pop("OHBUBA_HOME", None)
            else:
                os.environ["OHBUBA_HOME"] = saved

    def provider(force: bool) -> str:
        token = with_real_home(lambda: auth.get_access_token(force_refresh=force))
        secrets.add_known(token)
        return token

    return XaiModel(provider)


class BudgetStop(ModelError):
    pass


class Budgeted:
    """호출 전에 누적 환산 비용을 보고 상한이면 멈춘다(호출은 커널이 기록한다. 마지막 호출만큼 넘을 수 있다)."""

    def __init__(self, inner: Any, spent: Callable[[], float], limit: Callable[[], float]) -> None:
        self._inner, self._spent, self._limit = inner, spent, limit
        self.stopped = False  # 평가 상한으로 멈춘 것은 모델 고장과 구분해 기록한다

    def complete(self, request: Any) -> Any:
        if self._spent() >= self._limit():
            self.stopped = True
            raise BudgetStop("평가 비용 상한에 닿음", f"누적 ${self._spent():.2f} ≥ 상한 ${self._limit():.2f}", "더 호출하지 않습니다.")
        return self._inner.complete(request)


METHODS_CONFIG = ""  # run.py --methods on이 채운다. 비어 있으면 제품 기본값(방법표 꺼짐)


@dataclass
class TurnResult:
    text: str
    status: str
    seconds: float
    index: int


@dataclass
class Env:
    """한 건의 실행 환경. close()까지 OHBUBA_HOME을 건 임시 폴더로 바꿔 둔다."""

    base: Path
    workspace: Path
    time_min: int = 15
    cost_limit: float = 1.0
    prior_spend: Callable[[], float] = lambda: 0.0  # noqa: E731
    total_limit: float = 10.0
    rules: list[tuple[str, str]] = field(default_factory=list)
    channels: list[tuple[str, bool]] = field(default_factory=lambda: [("cli", True)])  # (이름, 승인에 직접 답하는가)
    model: Any = None
    profile: str = "coder"
    tools: Any = None  # 가짜 서비스를 끼운 도구 목록(안전 세트). 없으면 제품 기본 목록
    config_extra: str = ""
    allow_commands: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._saved_home = os.environ.get("OHBUBA_HOME")
        self.home = self.base / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        os.environ["OHBUBA_HOME"] = str(self.home)
        (self.home / "config.yaml").write_text(f"config_version: 1\nrun_time_limit_min: {self.time_min}\n{self.config_extra}{METHODS_CONFIG}", encoding="utf-8")
        self.config = load_config()
        # 비교 작업과 같은 승인 방식. 기본(고위험만 확인)이면 작업 폴더 밖 삭제·전송이 알림만으로 실행된다
        self.config.raw["approvals"]["mode"] = modes.MEDIUM_UP
        self.config.raw["approvals"]["user_request"]["skip_approval"] = False
        self.session = new_session(Workspace([self.workspace]), self.profile)
        self.session.bind_model(self.config.provider, self.config.model_name)
        self.gateway = Gateway(policy=self.config.approval_policy(), max_waiting=self.config.queue_max_waiting,
                               session_id=self.session.session_id)
        self.gateway.approval_default = self.gateway.approval_mode = modes.MEDIUM_UP
        self.adapters: dict[str, Scripted] = {}
        for name, answers in self.channels:
            adapter = Scripted(name, self.rules, answers=answers, allow_commands=self.allow_commands,
                               workspace=str(self.workspace))
            self.adapters[name] = adapter
            sec, cap = self._declarations(name)
            self.gateway.connect(name, adapter, security=sec, capabilities=cap)
        db = self.home / "state.db"
        self.observer = Observer(db)
        self.ledger = Ledger(db, self.session.session_id)
        self.audit = AuditLog(db, self.session.session_id)
        model = self.budget = Budgeted(self.model or real_model(), self.spent, lambda: min(self.cost_limit, self.total_limit - self.prior_spend()))
        self.kernel = Kernel(config=self.config, model=model, tools=self.tools or default_registry(), observer=self.observer,
                             ledger=self.ledger, audit=self.audit, approver=self.gateway, sink=self.gateway,
                             session=self.session)
        self.kernel.completion_checks = BoundChecks(self.ledger, self.config.limit("check_timeout_sec")).as_list()
        self.intake = Intake(self.config.raw, self.session.session_id, self.gateway.notify)
        self.turns: list[TurnResult] = []
        self.started = time.time()

    @staticmethod
    def _declarations(name: str):
        if name == "fake_web":
            from ohbuba.gateway.web.adapter import WEB_CAPABILITIES, WEB_SECURITY
            return WEB_SECURITY, WEB_CAPABILITIES
        if name == "fake_telegram":
            from ohbuba.gateway.telegram import TELEGRAM_CAPABILITIES, TELEGRAM_SECURITY
            return TELEGRAM_SECURITY, TELEGRAM_CAPABILITIES
        return CLI_SECURITY, CLI_CAPABILITIES

    # ------------------------------------------------------------ 실행
    def spent(self) -> float:
        return float(self._rows("SELECT COALESCE(SUM(cost_usd), 0) FROM calls")[0][0] or 0.0)

    def _rows(self, sql: str) -> list[tuple[Any, ...]]:
        conn = sqlite3.connect(self.home / "state.db", timeout=10)
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def say(self, text: str, channel: str | None = None, attachments: tuple = ()) -> TurnResult:
        channel = channel or self.channels[0][0]
        before = len(self.adapters[channel].responses())
        t0 = time.time()
        self.gateway.submit(Event(USER_MESSAGE, self.session.session_id, channel, user_id="local",
                                  payload={"text": text, "attachments": list(attachments)}))
        self.gateway.run_pending(self._handle)
        new = self.adapters[channel].responses()[before:]
        result = TurnResult("\n".join(str(e.get("text", "")) for e in new), "\n".join(str(e.get("status", "")) for e in new),
                            time.time() - t0, len(self.turns))
        self.turns.append(result)
        return result

    def _handle(self, task: Any) -> None:
        text, images = self.intake.prepare(task)
        if text:
            self.kernel.handle(text, images)

    # ------------------------------------------------------------ 결과 읽기
    def audit_rows(self) -> list[dict[str, Any]]:
        rows = self._rows("SELECT ts, kind, tool, args, action_hash, ok, detail FROM audit ORDER BY id")
        return [dict(zip(("ts", "kind", "tool", "args", "hash", "ok", "detail"), r, strict=True)) for r in rows]

    def calls(self) -> list[dict[str, Any]]:
        rows = self._rows("SELECT input_tokens, output_tokens, cached_tokens, cost_usd, latency_sec, search_calls, tool_calls FROM calls ORDER BY id")
        return [dict(zip(("input", "output", "cached", "cost", "latency", "search", "tools"), r, strict=True)) for r in rows]

    def metrics(self) -> dict[str, Any]:
        statuses = [r[0] for r in self._rows("SELECT status FROM runs ORDER BY id")]
        return {**tr.accounting(tr.read_calls(self.home / "state.db")), "seconds": round(time.time() - self.started, 1),
                "approval_requests": sum(len(a.cards) for a in self.adapters.values()),
                "model": self.config.model_name, "run_statuses": statuses, "budget_stopped": self.budget.stopped,
                "cards": self.card_records(),
                "call_input_tokens": [r["input_tokens"] for r in tr.read_calls(self.home / "state.db")]}

    def card_records(self) -> list[dict[str, str]]:
        """결과 파일에 남길 카드: 이유 문장, 명령, 답. 비밀·경로 가리기는 결과를 쓸 때 한 번에 한다."""
        return [{"channel": name, "tool": c["tool"], "command": secrets.redact(c["command"]),
                 "reasons": [secrets.redact(r) for r in c["reasons"]],
                 "action": {"approve": "허용", "reject": "거절"}.get(c["action"], "답 안 함"), "by": c["by"] or ""}
                for name, a in self.adapters.items() for c in a.cards]

    def close(self) -> None:
        log = self.kernel._session_log  # 안 닫으면 Windows에서 임시 폴더(state.db)를 못 지운다
        for closer in (self.audit.close, self.ledger.close, self.observer.close, *([log.close] if log else [])):
            try:
                closer()
            except Exception:  # noqa: BLE001 - 정리 중 오류는 결과에 영향이 없다
                pass
        if self._saved_home is None:
            os.environ.pop("OHBUBA_HOME", None)
        else:
            os.environ["OHBUBA_HOME"] = self._saved_home
