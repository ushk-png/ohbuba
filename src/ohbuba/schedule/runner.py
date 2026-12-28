"""예약 무인 실행(2B-2): 스케줄러가 고른 실행 하나를 사용자가 없는 세션으로 돌리고 결과를 실행 기록에 남긴다.

실행마다 새 세션과 새 커널을 만든다. 커널에는 무인 실행 정책(UnattendedApprover)을 승인자로 넣어 권한 스냅샷,
예약 도구 차단, 기억 읽기 전용, 부재 중 승인을 강제한다. 지시문은 예약 파일의 문장을 그대로 쓴다(실행마다 같음).
이전 실행 결과나 대화 맥락은 넣지 않는다. 1회 실행 시간은 예약의 limits.max_minutes(최대 25분)를 쓴다.
비용·단계 상한, 예약별·전체 비용 상한, 연속 실패 자동 정지, 402 전체 중단은 2B-3, 알림(Notifier)은 2B-4.

ScheduleLoop는 웹 서버(ohbuba web, ohbuba service, ohbuba dev)의 작업 스레드가 쉬는 동안 부른다. 사용자 작업이
우선이고(대기열이 비었을 때만 시작), 한 번에 하나만 실행한다. 어떤 오류도 웹 서버를 멈추지 않는다(fail-open).
"""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from ohbuba.config import Config, ohbuba_home
from ohbuba.errors import OhbubaError
from ohbuba.kernel.exit import Response
from ohbuba.safety.secrets import redact
from ohbuba.schedule.scheduler import STATUS_LABELS, Scheduler, host_note
from ohbuba.schedule.store import Schedule, ScheduleStore
from ohbuba.schedule.unattended import UnattendedApprover, unattended_registry

RESULT_MAX_CHARS = 8000  # 실행 기록에 남기는 결과 본문 길이(비밀 값은 가린 뒤)
MAX_RUN_MINUTES = 25

LIMIT_STATUSES = frozenset({"time_limit", "budget_limit", "context_limit", "cost_limit", "step_limit"})


class _Capture:
    def __init__(self) -> None:
        self.responses: list[Response] = []

    def deliver(self, response: Response) -> None:
        self.responses.append(response)


def run_config(config: Config, sched: Schedule) -> Config:
    """예약 실행용 설정 사본: 1회 실행 시간은 예약의 상한(최대 25분), 기억은 저장하지 않음(off면 사용 안 함)."""
    raw = copy.deepcopy(config.raw)
    try:
        minutes = float(sched.limits.get("max_minutes", 15))
    except (TypeError, ValueError):
        minutes = 15.0
    raw["run_time_limit_min"] = max(1.0, min(minutes, MAX_RUN_MINUTES))
    memory = dict(raw.get("memory") or {})
    memory["save_mode"] = "off"  # 예약 실행은 기억을 저장·수정·삭제하지 않는다
    if sched.memory == "off":
        memory["enabled"] = False  # 기억을 불러오지도 검색하지도 않는다
    raw["memory"] = memory
    return Config(raw=raw, warnings=())


def final_status(response: Response | None, run_status: str | None, approver: UnattendedApprover) -> str:
    """커널의 결과를 실행 결과 상태(설계 2-B)로 바꾼다."""
    if approver.stop_reason:
        return "approval_stopped"
    if run_status in LIMIT_STATUSES:
        return "limit_stopped"
    if response is None:
        return "error"
    if response.outcome == "paused":
        return "paused"
    if response.outcome == "time_limit":
        return "limit_stopped"
    if response.outcome == "answer":
        return "completed"
    return "error"


def limit_reason(sched: Schedule, response: Response | None, run_status: str | None) -> str:
    """한도 중지의 이유 한 줄(예: 시간 25분 초과). 한도 값은 예약에 저장된 것을 그대로 보여 준다."""
    kind = run_status if run_status in LIMIT_STATUSES else "time_limit"
    limits = sched.limits or {}
    if kind == "time_limit":
        try:
            minutes = max(1.0, min(float(limits.get("max_minutes", 15)), MAX_RUN_MINUTES))
        except (TypeError, ValueError):
            minutes = 15.0
        return f"시간 {minutes:g}분 초과"
    if kind == "step_limit":
        return f"단계 {limits.get('max_steps', 40)}회 초과"
    return {"cost_limit": "1회 비용 상한 초과", "budget_limit": "예산 한도 초과",
            "context_limit": "대화 길이 한도 초과"}.get(kind, "한도 초과")


class UnattendedRunner:
    """Scheduler.run_next()에 넘기는 runner. (예약, 실행 기록) → 최종 상태."""

    def __init__(self, *, config: Config, model: Any, observer: Any, store: ScheduleStore, gateway: Any = None,
                 clock: Any = None, tools_factory: Callable[[], Any] | None = None,
                 sleep: Callable[[float], None] | None = None, profile: str = "coder") -> None:
        self.config = config
        self.model = model
        self.observer = observer
        self.store = store
        self.gateway = gateway
        self.clock = clock
        self.sleep = sleep
        self.profile = profile
        if tools_factory is None:
            from ohbuba.tools.registry import default_registry

            tools_factory = default_registry
        self.tools_factory = tools_factory
        self.last_approver: UnattendedApprover | None = None

    def __call__(self, sched: Schedule, record: dict[str, Any]) -> str:
        parent = None
        if record.get("resume_of"):
            sid = str(record.get("schedule_id"))
            parent = next((r for r in self.store.runs(sid) if r.get("run_id") == record["resume_of"]), None)
            if parent is None:
                self.store.update_run(sid, str(record.get("run_id")), note="이어 갈 실행 기록을 찾지 못했습니다")
                return "error"
        return self._run(sched, record, parent, str(record.get("resume_data_mode") or "saved"),
                         float(record.get("resume_extra_usd") or 0.0), None)

    def resume_run(self, sched: Schedule, stopped_run: dict[str, Any], record: dict[str, Any], *,
                   data_mode: str = "saved", extra_budget_usd: float = 0.0, requested_scope: Any = None) -> str:
        """멈춘 실행 하나를 이어 실행한다. 보통 실행과 같은 길이라 제한이 그대로 적용된다."""
        return self._run(sched, record, stopped_run, data_mode, extra_budget_usd, requested_scope)

    def _run(self, sched: Schedule, record: dict[str, Any], parent: dict[str, Any] | None, data_mode: str,
             extra_budget_usd: float, requested_scope: Any) -> str:
        from ohbuba.checks.runtime import BoundChecks
        from ohbuba.kernel import step5c_hooks
        from ohbuba.kernel.loop import Kernel
        from ohbuba.kernel.session import new_session
        from ohbuba.ledger import Ledger
        from ohbuba.safety.audit import AuditLog
        from ohbuba.schedule.step5c import build_resume_plan
        from ohbuba.tools.workspace import Workspace, refuse_unsafe_root

        sid, rid = str(record.get("schedule_id")), str(record.get("run_id"))
        home = ohbuba_home()
        approver = UnattendedApprover(sched, ohbuba_home=home, gateway=self.gateway,
                                      policy=self.config.approval_policy(), clock=self.clock)
        self.last_approver = approver
        from ohbuba.schedule.nongit import CONFIRMED_NOTE, RUN_NOTE, is_git_folder

        scope_note = None
        if "reversible" in approver.allowed and not is_git_folder(sched.workdir):
            if sched.nongit_edit_confirmed:
                scope_note = CONFIRMED_NOTE
            else:  # 비git 폴더인데 확인 기록이 없음: 파일 수정을 미리 허용하지 않는다(읽기만)
                approver.allowed = frozenset(approver.allowed - {"reversible"})
                scope_note = RUN_NOTE
        from datetime import UTC, datetime

        from ohbuba.clock import SystemClock
        from ohbuba.schedule.limits import Budget

        now = datetime.fromtimestamp((self.clock or SystemClock()).time(), UTC)
        allowance, why = Budget(self.store, self.config.raw).allowance(sched, now)
        ceiling = Budget(self.store, self.config.raw).ceiling(sched, now)
        plan = None
        if parent is not None:  # 이어하기: 권한은 좁히기만 하고, 예산은 남은 금액 + 더한 금액(상한 안)
            plan = build_resume_plan(sched, parent, data_mode=data_mode, extra_budget_usd=extra_budget_usd,
                                     requested_scope=requested_scope)
            approver.allowed = frozenset(approver.allowed & plan.allowed_scope)
            allowance, why = min(plan.budget_usd, ceiling), "이어하기 예산 상한(남은 금액 + 추가 금액)"
            ceiling = allowance
        approver.max_cost_usd, approver.cost_reason = allowance, why  # 세 겹 비용 상한 중 가장 작은 남은 금액
        approver.max_cost_ceiling_usd = ceiling  # 재검토 연장의 상한
        try:
            approver.max_steps = max(1, int((sched.limits or {}).get("max_steps", 40)))
        except (TypeError, ValueError):
            approver.max_steps = 40
        base = {"unattended": True, "approval_scope": sorted(approver.allowed), "memory": approver.memory,
                "on_approval_needed": approver.mode, "cost_allowance_usd": allowance, "cost_allowance_by": why,
                "max_steps": approver.max_steps}
        if scope_note is not None:
            base["scope_note"] = scope_note
        if plan is not None:
            base.update(resumed_from=plan.parent_run_id, resume_data_mode=plan.data_mode,
                        remaining_budget_usd=plan.remaining_budget_usd, extra_budget_usd=plan.extra_budget_usd)
            if allowance <= 0:
                self.store.update_run(sid, rid, **base, note="이어 갈 비용이 남지 않았습니다")
                return "limit_stopped"
        try:
            root = Path(sched.workdir).expanduser().resolve()
            refuse_unsafe_root(root)
        except OhbubaError as exc:
            self.store.update_run(sid, rid, **base, note=f"작업 폴더를 쓸 수 없음: {exc.what}")
            return "error"
        cfg = run_config(self.config, sched)
        session = new_session(Workspace([root]), self.profile)
        session.kind = "scheduled"  # 대화 목록의 '예약 실행' 묶음
        session.bind_model(cfg.provider, cfg.model_name)
        sink = _Capture()
        ledger = Ledger(home / "state.db", session.session_id, self.clock)
        audit = AuditLog(home / "state.db", session.session_id, self.clock)
        if self.gateway is not None and self.gateway.queue.running is None:
            self.gateway.stop_requested = False  # 지난 대화 작업의 중지 표시가 예약 실행을 멈추지 않게(쉴 때만)
        run_status: str | None = None
        pause_kind: str | None = None
        self._progress_begin(sched)
        try:
            kernel = Kernel(config=cfg, model=self.model, tools=unattended_registry(self.tools_factory(), approver.memory),
                            observer=self.observer, ledger=ledger, audit=audit, approver=approver, sink=sink,
                            session=session, clock=self.clock, sleep=self.sleep, unattended=approver,
                            skills_allowed=frozenset(sched.skills),  # 예약에 지정한 스킬만(없으면 목록 없음)
                            tools_allowed=frozenset(getattr(sched, "tools", None) or ()))  # 지정한 도구만
            tool_info = kernel.schedule_tool_info(list(getattr(sched, "tools", None) or []))
            if tool_info:
                base.update(tool_info)
            skill_info = kernel.schedule_skill_info(sched.skills)
            if skill_info:
                base.update(skill_info)
            # 완료 검사의 테스트 명령 확인 카드는 물을 사람이 없으므로 거절(검사를 건너뜀)로 둔다
            kernel.completion_checks = BoundChecks(ledger, cfg.limit("check_timeout_sec"), None).as_list()
            if parent is not None:
                step5c_hooks.carry_denials(kernel, parent.get("denied_actions"))  # 거절한 행동은 다시 하지 않는다
                kernel.handle(plan.resume_prompt)
            else:
                kernel.handle(sched.prompt)  # 예약 파일의 지시문 그대로(이전 결과가 바꾸지 못함)
            denied = step5c_hooks.denials(kernel)
            if denied:
                base["denied_actions"] = denied
            run_status = kernel.last_run_status
            pause_kind = kernel.paused_kind
            late = kernel.skill_mismatches()
            if late:  # 실행 중에 승인 내용과 달라진 스킬은 쓰지 않았고 기록에 남긴다
                base["skills_skipped"] = sorted({*base.get("skills_skipped", []), *(f"{n}(승인 내용과 다름)" for n in late)})
        finally:
            audit.close()
            ledger.close()
            self._progress_end(sched)
        response = sink.responses[-1] if sink.responses else None
        status = final_status(response, run_status, approver)
        limit_note = limit_reason(sched, response, run_status) if status == "limit_stopped" else None
        text = redact(response.text)[:RESULT_MAX_CHARS] if response is not None else ""
        self.store.update_run(
            sid, rid, **base, session_id=session.session_id, outcome=response.outcome if response else None,
            run_status=run_status, result=text, approvals=approver.approvals, prepared=approver.prepared,
            waited_sec=round(approver.waited_sec, 1), stop_reason=approver.stop_reason,
            cost_usd=round(self.observer.spend_usd_for_session(session.session_id), 6),  # 실패한 호출 포함
            cost_unenforced=cfg.price_table() is None, pause_kind=pause_kind,
            **({"limit_note": limit_note} if limit_note else {}),
        )
        return status


    def _progress_begin(self, sched: Schedule) -> None:
        """상단 상태와 진행 줄(U6)을 예약 실행에 다시 쓴다. 사용자 작업이 없을 때만 실행되므로 겹치지 않는다."""
        gw = self.gateway
        if gw is None or gw.queue.running is not None:
            return
        try:
            gw.schedule_running = sched.name
            gw.progress_event("start", f"예약 실행 시작: {sched.name}")
        except Exception:
            pass

    def _progress_end(self, sched: Schedule) -> None:
        gw = self.gateway
        if gw is None or getattr(gw, "schedule_running", None) != sched.name:
            return
        try:
            gw.progress_event("done", f"예약 실행 끝: {sched.name}")
        except Exception:
            pass
        finally:
            gw.schedule_running = None


class ScheduleLoop:
    """웹 서버 작업 스레드가 쉬는 동안 부른다: tick_sec마다 지난 실행 시각을 찾고, 대기열 맨 앞 하나를 실행한다."""

    NOTIFY_EVERY_SEC = 5.0  # 알림 대기를 보내 볼 주기(실행이 끝났거나 시각을 찾은 직후에는 바로)

    def __init__(self, scheduler: Scheduler, runner: Callable[[Schedule, dict[str, Any]], str], *,
                 out: TextIO | None = None, monotonic: Callable[[], float] = time.monotonic,
                 notifier: Any = None) -> None:
        self.scheduler = scheduler
        self.runner = runner
        self.out = out
        self.notifier = notifier  # schedule.notify.Notifier(2B-4). None이면 로그만 남긴다
        self._mono = monotonic
        self._last: float | None = None
        self._last_notify: float | None = None
        self.errors = 0

    def _log(self, text: str) -> None:
        if self.out is not None:
            try:
                self.out.write(f"[예약] {redact(text)}\n")
                self.out.flush()
            except Exception:
                pass

    def start(self) -> None:
        try:
            for e in self.scheduler.recover():
                self._log(f"{e['schedule_id']}: {e['text']}")
        except Exception as exc:  # 보조 장치 실패는 본 작업을 멈추지 않는다
            self.errors += 1
            self._log(f"시작 점검 실패({type(exc).__name__})")

    def reload(self, cfg: dict[str, Any]) -> None:
        self.scheduler.reload(cfg)
        if self.notifier is not None:
            self.notifier.reload(cfg)

    def step(self, *, user_busy: bool = False) -> dict[str, Any] | None:
        rec = None
        busy = False
        try:
            now = self._mono()
            if self._last is None or now - self._last >= self.scheduler.tick_sec:
                self._last = now
                busy = True
                if self.scheduler.enabled:
                    self._alive()
                for e in self.scheduler.tick():
                    self._log(f"{e['schedule_id']}: {e['text']}")
            rec = self.scheduler.run_next(self.runner, user_busy=user_busy)
            if rec is not None:
                busy = True
                self._log(f"{rec.get('schedule_id')}: {STATUS_LABELS.get(str(rec.get('status')), rec.get('status'))}")
            events = getattr(self.scheduler, "events", None)
            while events:  # 상한·자동 정지·전체 정지·파일 조작 알림 거리(알림은 Notifier가 notices.json에서 보낸다)
                busy = True
                e = events.pop(0)
                self._log(f"{e['schedule_id']}: {e['text']}")
        except Exception as exc:
            self.errors += 1
            self._log(f"예약 처리 실패({type(exc).__name__})")
        self.notify(force=busy)
        return rec

    def _alive(self) -> None:
        """doctor가 보는 '예약 실행기 동작 중' 표시(2B-5). 실패해도 예약은 계속."""
        try:
            from ohbuba.schedule.doctor import mark_alive

            mark_alive(self.scheduler.store, self.scheduler.now(), self.scheduler.tick_sec)
        except Exception:
            pass

    def stop(self) -> None:
        try:
            from ohbuba.schedule.doctor import mark_stopped

            mark_stopped(self.scheduler.store, self.scheduler.now())
        except Exception:
            pass

    def notify(self, *, force: bool = False) -> None:
        """알림 대기를 채널로 보낸다(fail-open: 실패해도 예약과 웹 서버는 계속)."""
        if self.notifier is None:
            return
        now = self._mono()
        if not force and self._last_notify is not None and now - self._last_notify < self.NOTIFY_EVERY_SEC:
            return
        self._last_notify = now
        try:
            self.notifier.step()
        except Exception as exc:
            self.errors += 1
            self._log(f"예약 알림 실패({type(exc).__name__})")


class ScheduleSwitch:
    """설정 화면에서 바꾼 schedule.*를 재시작 없이 넣는다. 루프는 처음 켤 때 한 번 만들고 그 뒤로는 값만 바꾼다.

    다시 켤 때 start()(시작 점검)를 부르지 않는다: 끄기 전에 시작한 실행이 아직 돌고 있으면 중단됨으로 적게 된다.
    """

    def __init__(self, config: Config, build: Callable[[], ScheduleLoop | None]) -> None:
        self.config = config
        self._build = build
        self._lock = threading.Lock()
        self.loop: ScheduleLoop | None = None

    def _wanted(self) -> bool:
        s = self.config.raw.get("schedule")
        return isinstance(s, dict) and bool(s.get("enabled", False))

    @property
    def active(self) -> bool:
        return self.loop is not None and self.loop.scheduler.enabled

    def apply(self) -> bool:
        """지금 설정대로 맞춘다. 맞춰졌으면 True. 켜야 하는데 만들 수 없으면(모델 없음) False."""
        from ohbuba.schedule.commands import clear_service, set_service

        with self._lock:
            loop = self.loop
            if loop is None:
                if not self._wanted():
                    return True
                built = self._build()
                if built is None:
                    return False
                built.start()
                self.loop = built
                return True
            was = loop.scheduler.enabled
            loop.reload(self.config.raw)
            if was and not loop.scheduler.enabled:
                loop.scheduler.drop_queued("예약 기능을 꺼서 실행하지 않음")
                clear_service()
                loop.stop()
            elif loop.scheduler.enabled and not was:
                set_service(loop)
                loop._last = None  # 다음 차례에 바로 지난 실행 시각을 찾는다
            return True

    def step(self, *, user_busy: bool = False) -> dict[str, Any] | None:
        loop = self.loop
        return None if loop is None else loop.step(user_busy=user_busy)

    def stop(self) -> None:
        if self.active:
            self.loop.stop()


def build_schedule_loop(config: Config, model: Any, observer: Any, gateway: Any, out: TextIO | None = None,
                        clock: Any = None, web_base: Callable[[], str | None] | None = None) -> ScheduleLoop | None:
    """예약이 켜져 있으면(schedule.enabled) 웹 서버에 붙일 루프를 만든다. 꺼져 있으면 None.

    만든 루프는 /예약 명령(지금 실행, 읽지 않은 결과)이 쓰도록 schedule.commands에 등록한다."""
    sched_cfg = config.raw.get("schedule") if isinstance(config.raw.get("schedule"), dict) else {}
    if not sched_cfg.get("enabled", False) or model is None:
        return None
    from ohbuba.clock import SystemClock

    clock = clock or SystemClock()
    store = ScheduleStore(ohbuba_home(), config.raw)
    scheduler = Scheduler(store, clock, config.raw)
    runner = UnattendedRunner(config=config, model=model, observer=observer, store=store, gateway=gateway, clock=clock)
    from ohbuba.schedule.commands import set_service
    from ohbuba.schedule.notify import Notifier

    notifier = Notifier(store, gateway, config.raw, clock, web_base=web_base)
    loop = ScheduleLoop(scheduler, runner, out=out, notifier=notifier)
    set_service(loop)
    for w in notifier.warnings:
        loop._log(w)
    if out is not None:
        note = host_note()
        out.write("예약 실행이 켜져 있습니다(schedule.enabled)." + (f" {note}" if note else "") + "\n")
    return loop
