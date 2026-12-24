"""시험 도우미: 가짜 시계, 기록하는 sink, 커널 조립."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ohbuba.config import Config, ohbuba_home
from ohbuba.kernel.exit import Response
from ohbuba.kernel.loop import Kernel
from ohbuba.kernel.session import Session, new_session
from ohbuba.ledger import Ledger
from ohbuba.models.fake import FakeModel
from ohbuba.observe import Observer
from ohbuba.safety.audit import AuditLog
from ohbuba.tools.registry import default_registry
from ohbuba.tools.workspace import Workspace
from real_home_guard import require_temp_home


class FakeClock:
    def __init__(self) -> None:
        self.t = 1_700_000_000.0

    def monotonic(self) -> float:
        return self.t

    def time(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


@dataclass
class RecordingSink:
    responses: list[Response] = field(default_factory=list)

    def deliver(self, response: Response) -> None:
        self.responses.append(response)


@dataclass
class Rig:
    kernel: Kernel
    model: FakeModel
    sink: RecordingSink
    observer: Observer
    ledger: Ledger
    audit: AuditLog
    session: Session
    workspace_root: Path


def make_rig(tmp_path: Path, steps, *, clock=None, config: Config | None = None, checks=None,
             approver=None, workspace_root: Path | None = None, tools=None, sleep=None) -> Rig:
    require_temp_home()
    root = workspace_root or tmp_path / "ws"
    root.mkdir(exist_ok=True)
    model = FakeModel(steps)
    sink = RecordingSink()
    observer = Observer(ohbuba_home() / "state.db", clock)
    session = new_session(Workspace([root]))
    ledger = Ledger(ohbuba_home() / "state.db", session.session_id, clock)
    audit = AuditLog(ohbuba_home() / "state.db", session.session_id, clock)
    kernel = Kernel(
        config=config or Config(),
        model=model,
        tools=tools or default_registry(),
        observer=observer,
        ledger=ledger,
        audit=audit,
        approver=approver,
        sink=sink,
        session=session,
        clock=clock,
        checks=checks,
        sleep=sleep or (lambda seconds: None),  # 시험이 실제로 기다리지 않게
    )
    return Rig(kernel, model, sink, observer, ledger, audit, session, root)


class ScriptedApprover:
    """승인 대역. answers는 한 번에 하나씩 소비하고, 다 쓰면 마지막 값을 반복한다."""

    def __init__(self, answers=False, on_ask=None) -> None:
        self.answers = list(answers) if isinstance(answers, (list, tuple)) else [answers]
        self.on_ask = on_ask  # 승인한 뒤 실행 전에 일어나는 일을 흉내 낼 때(예: 인자 바꿔치기)
        self.cards = []

    def ask(self, card) -> bool:
        self.cards.append(card)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if answer and self.on_ask:
            self.on_ask(card)
        return answer
