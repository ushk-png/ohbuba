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
from ohbuba.tools.registry import default_registry
from ohbuba.tools.workspace import Workspace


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
    session: Session
    workspace_root: Path


def make_rig(tmp_path: Path, steps, *, clock=None, config: Config | None = None, checks=None) -> Rig:
    root = tmp_path / "ws"
    root.mkdir(exist_ok=True)
    model = FakeModel(steps)
    sink = RecordingSink()
    observer = Observer(ohbuba_home() / "state.db", clock)
    session = new_session(Workspace([root]))
    ledger = Ledger(ohbuba_home() / "state.db", session.session_id, clock)
    kernel = Kernel(
        config=config or Config(),
        model=model,
        tools=default_registry(),
        observer=observer,
        ledger=ledger,
        sink=sink,
        session=session,
        clock=clock,
        checks=checks,
    )
    return Rig(kernel, model, sink, observer, ledger, session, root)
