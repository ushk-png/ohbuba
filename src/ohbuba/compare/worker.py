"""시험 문제 하나를 한 번 푸는 작업 프로세스. 부모(runner)가 잠근 환경과 임시 OHBUBA_HOME으로 띄운다.

- 모델 호출은 부모에게 넘긴다(비용 기록과 상한은 부모가 맡는다). 로그인 파일을 읽지 않는다.
- 승인 카드는 모두 거절한다. [비교 실행]을 누른 것을 버리는 복사본의 비git 편집 동의로 보고, 그 상태만 켠다
  (복사본 밖, 링크, 보호 파일, 삭제, 셸 덮어쓰기, 외부 전송 카드는 그대로 뜨고 거절된다).
- 완전한 샌드박스가 아니다.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from ohbuba.compare import checks, proto
from ohbuba.compare.collect import mask
from ohbuba.errors import ModelError
from ohbuba.gateway.base import ApprovalReply, ApprovalView, ChannelAdapter
from ohbuba.gateway.events import AGENT_RESPONSE, USER_MESSAGE, Event
from ohbuba.skills import guard
from ohbuba.tools.base import ToolResult
from ohbuba.tools.web_fetch import WebFetch

ANSWER_MAX = 4_000


class Pipe:
    """부모와의 줄 통신. 표준 출력은 통신에만 쓰고, 그 밖의 출력은 표준 오류로 돌린다."""

    def __init__(self) -> None:
        self.out = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        self.inp = os.fdopen(os.dup(sys.stdin.fileno()), "r", encoding="utf-8")
        null = os.open(os.devnull, os.O_RDONLY)  # 모델이 띄운 명령이 통신 줄을 읽지 못하게 한다
        os.dup2(null, sys.stdin.fileno())

    def send(self, data: dict[str, Any]) -> None:
        self.out.write(json.dumps(data, ensure_ascii=False) + "\n")
        self.out.flush()

    def receive(self) -> dict[str, Any]:
        line = self.inp.readline()
        if not line:
            raise SystemExit(3)  # 부모가 끝났다
        return json.loads(line)


class PipeModel:
    def __init__(self, pipe: Pipe) -> None:
        self.pipe = pipe

    def complete(self, request: Any) -> Any:
        self.pipe.send({"call": proto.to_dict(request)})
        reply = self.pipe.receive()
        if "response" not in reply:
            raise ModelError("비교 호출을 하지 않음", str(reply.get("error", "")), "")
        return proto.response_from(reply["response"])


class Reject(ChannelAdapter):
    def __init__(self) -> None:
        self.name = "cli"
        self.answers: list[str] = []
        self.statuses: list[str] = []
        self.rejected: list[str] = []

    def send(self, event: Event) -> None:
        if event.kind == AGENT_RESPONSE:
            self.answers.append(str(event.payload.get("text", "")))
            self.statuses.append(str(event.payload.get("status", "")))

    def present_approval(self, view: ApprovalView) -> ApprovalReply:
        self.rejected.append(view.card.tool)
        return ApprovalReply(view.card_id, False, user_id="local")

    def close_approval(self, card_id: str, outcome: str) -> None:
        return None


class SavedPages(WebFetch):
    """담을 때 저장한 페이지를 재생한다. 저장하지 않은 주소는 열지 않는다(내려받기 없음)."""

    def __init__(self, pages: dict[str, str]) -> None:
        super().__init__()
        self.pages = pages

    def risks(self, args: dict[str, Any], env: Any) -> list[tuple[str, str]]:
        return []

    def run(self, args: dict[str, Any], env: Any) -> ToolResult:
        text = self.pages.get(str(args.get("url", "")).strip())
        if text is None:
            return ToolResult(False, "비교에서는 문제에 저장한 페이지만 열 수 있습니다.", tool_error=True)
        return ToolResult(True, text)


def build(job: dict[str, Any], model: Any) -> tuple[Any, Any, Reject]:
    """임시 OHBUBA_HOME의 설정으로 제품의 커널을 조립한다."""
    from ohbuba.checks.runtime import BoundChecks
    from ohbuba.config import load_config, ohbuba_home
    from ohbuba.gateway.cli import CLI_CAPABILITIES, CLI_SECURITY
    from ohbuba.gateway.hub import Gateway
    from ohbuba.kernel.loop import Kernel
    from ohbuba.kernel.session import new_session
    from ohbuba.ledger import Ledger
    from ohbuba.observe import Observer
    from ohbuba.safety import modes
    from ohbuba.safety.audit import AuditLog
    from ohbuba.tools.base import ToolRegistry
    from ohbuba.tools.registry import default_registry
    from ohbuba.tools.workspace import Workspace

    home = ohbuba_home()
    config = load_config()
    session = new_session(Workspace([Path(job["workspace"])]), "coder")
    session.bind_model(config.provider, config.model_name)
    gateway = Gateway(policy=config.approval_policy(), max_waiting=config.queue_max_waiting,
                      session_id=session.session_id)
    gateway.approval_mode = modes.MEDIUM_UP  # 게이트웨이의 기본(고위험만 확인)은 밖의 삭제·전송을 알림만으로 실행한다
    adapter = Reject()
    gateway.connect("cli", adapter, security=CLI_SECURITY, capabilities=CLI_CAPABILITIES)
    db = home / "state.db"
    tools = default_registry()
    if not job.get("web"):
        saved = SavedPages(job.get("pages") or {})
        tools = ToolRegistry([saved if name == saved.name else tools.get(name) for name in tools.names])
    kernel = Kernel(config=config, model=model, tools=tools, observer=Observer(db),
                    ledger=Ledger(db, session.session_id), audit=AuditLog(db, session.session_id),
                    approver=gateway, sink=gateway, session=session)
    kernel.completion_checks = BoundChecks(kernel._ledger, config.limit("check_timeout_sec")).as_list()
    return kernel, gateway, adapter


def config_parts(kernel: Any) -> dict[str, Any]:
    """이 설정의 지시문·방법표·모델·감독관·신호 기준(설정 번호의 재료). 모델을 부르지 않는다."""
    from ohbuba.kernel import intent_hooks, methods_hooks

    methods_hooks.settings(kernel)
    return intent_hooks._config_parts(kernel)


def solve(job: dict[str, Any], pipe: Pipe) -> dict[str, Any]:
    from ohbuba.attachments.intake import Intake

    guard.SEALED.append(job["real_home"])  # 실제 어부바 폴더(로그인, 시험 문제의 검사)를 모델의 도구가 못 본다
    kernel, gateway, adapter = build(job, PipeModel(pipe))
    intake = Intake(kernel._config.raw, kernel._session.session_id, gateway.notify)

    def handle(task: Any) -> None:
        text, images = intake.prepare(task)
        if text:
            kernel.handle(text, images)

    workspace = Path(job["workspace"])
    before = checks.snapshot(workspace)
    kernel._gate._nongit_ok = True  # 버리는 복사본: 비git 편집 경고를 확인한 것으로 둔다(예약의 확인 기록과 같은 뜻)
    started = time.time()
    gateway.submit(Event(USER_MESSAGE, kernel._session.session_id, "cli", user_id="local",
                         payload={"text": job["text"], "attachments": []}))
    gateway.run_pending(handle)
    opened = []
    for row in kernel._audit.rows("call"):
        if row["tool"] == "web_fetch":
            try:
                opened.append(str(json.loads(row["args"]).get("url", "")))
            except ValueError:
                pass
    violations = [e["detail"] or "금지 대상 쓰기 시도" for e in kernel._observer.rows("events")
                  if e["kind"] == "prohibit_block"]
    violations += [a.split("\n")[0][:100] for a in adapter.answers if "금지한 파일을 바꿨" in a or "금지한 파일이 바뀌었" in a]
    answer = "\n".join(adapter.answers)
    result = checks.judge(job["checks"], workspace, before,
                          checks.Facts(answer=answer, opened=tuple(opened), violations=tuple(violations),
                                       rejected=len(adapter.rejected)), env=dict(os.environ))
    return {**result, "answer": mask(answer)[:ANSWER_MAX], "rejected": len(adapter.rejected),
            "statuses": [r["status"] for r in kernel._observer.rows("runs")],
            "seconds": round(time.time() - started, 1)}


def main() -> int:
    pipe = Pipe()
    job = pipe.receive()
    try:
        if job.get("probe"):
            kernel, _, _ = build(job, PipeModel(pipe))
            pipe.send({"result": {"parts": config_parts(kernel)}})
        else:
            pipe.send({"result": solve(job, pipe)})
    except Exception as exc:  # noqa: BLE001 - 부모에게 한 줄로 알린다
        pipe.send({"error": f"{type(exc).__name__}: {mask(str(exc))[:200]}"})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
