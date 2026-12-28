"""스케줄러 중심(2B-1): 지난 실행 시각 찾기, 놓침·유예·중복 방지, 대기열(한 번에 하나).

스케줄러는 OhBuba의 장기 실행 프로세스(ohbuba service, 웹 서버) 안에서 tick_sec(기본 30초)마다 tick()을 부른다.
운영체제 스케줄러는 쓰지 않으므로 프로세스가 켜져 있을 때만 동작한다. 실제 무인 실행(권한 스냅샷, 예약 도구 차단,
부재 중 승인)은 2B-2가 run_next()에 넘기는 runner로 붙인다. 2B-1은 runner를 함수로 받기만 한다.

놓친 실행 규칙(설계 2-B "놓친 실행"):
- 놓친 칸이 하나이고 유예(catchup_grace_min, 기본 30분) 안: 한 번 실행하고 "늦게 실행됨"으로 표시
- 하나인데 유예 밖: 실행하지 않고 "놓침" 기록
- 여러 칸: 몰아서 실행하지 않고 모두 건너뛰며 "N회 놓침" 기록
- 한 번 예약이 유예 밖: 놓침으로 기록하고 꺼서 사용자가 다시 정하게 함
- 실행 도중 프로세스가 죽음: 다시 시작할 때 "중단됨"으로 기록하고 다시 실행하지 않음
실행 칸마다 실행 ID(UTC 시각)를 정하고 그 기록 파일을 배타적으로 만들어, 재시작·시계 변경·서머타임 겹침에서도 한 번만 처리한다.
"""

from __future__ import annotations

import sys
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ohbuba.clock import Clock
from ohbuba.schedule import resume
from ohbuba.schedule.limits import Budget, consecutive_failures
from ohbuba.schedule.store import Schedule, ScheduleStore

# 실행 결과 상태(설계 2-B "실행 결과 상태"). skipped는 대기열이 가득 찼거나 같은 예약이 실행 중이거나 작업 폴더가 없어
# 시작하지 않은 실행이다. queued·running은 진행 중 상태다
STATUS_LABELS = {
    "queued": "대기 중",
    "running": "실행 중",
    "completed": "완료",
    "limit_stopped": "한도 중지",
    "approval_stopped": "승인 필요로 멈춤",
    "error": "오류",
    "paused": "일시 정지",
    "missed": "놓침",
    "interrupted": "중단됨",
    "skipped": "건너뜀",
}
FINAL = frozenset(STATUS_LABELS) - {"queued", "running"}
_MAX_COUNT = 10_000  # 놓친 칸 세기 상한(넘으면 "10000회 이상")

Runner = Callable[[Schedule, dict[str, Any]], str]  # 실행하고 최종 상태를 돌려준다(2B-2가 만든다)


def host_note(platform: str = sys.platform) -> str | None:
    """예약이 언제 동작하는지 안내. ohbuba service(백그라운드 서비스)는 지금 macOS만 지원한다."""
    if platform == "darwin":
        return None
    return "이 OS에서는 백그라운드 서비스(ohbuba service)가 없어, 터미널이나 웹(ohbuba web)이 실행 중일 때만 예약이 동작합니다"


def run_id(slot: datetime) -> str:
    return slot.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat(timespec="seconds")


def _parse(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if isinstance(text, str) else None
    except ValueError:
        return None


@dataclass
class Due:
    schedule_id: str
    run_id: str
    slot: datetime
    late: bool
    manual: bool = False  # 사용자가 `/예약 실행 <ID>`로 직접 시작한 실행(2B-4)


class Scheduler:
    def __init__(self, store: ScheduleStore, clock: Clock, cfg: dict[str, Any]) -> None:
        self.store = store
        self.clock = clock
        self.reload(cfg)
        self._resume_lock = threading.Lock()
        self.events: list[dict[str, Any]] = []  # run_next가 만든 알림 거리(ScheduleLoop가 가져간다)
        self.queue: deque[Due] = deque()
        self.running: Due | None = None
        self._lock = threading.Lock()

    def reload(self, cfg: dict[str, Any]) -> None:
        """schedule.* 설정을 다시 읽는다(시작할 때와 설정 화면에서 바꿨을 때). 대기열과 실행 상태는 그대로다."""
        s = cfg.get("schedule", {}) if isinstance(cfg.get("schedule"), dict) else {}
        self.enabled = bool(s.get("enabled", False))
        self.tick_sec = float(s.get("tick_sec", 30))
        self.grace = timedelta(minutes=float(s.get("catchup_grace_min", 30)))
        self.max_queue = int(s.get("max_queue", 5))
        self.fail_cap = max(1, int(s.get("auto_disable_after_failures", 3)))
        self.budget = Budget(self.store, cfg)  # 예약별·전체 비용 상한(2B-3)
        self._cfg = cfg

    def drop_queued(self, note: str) -> None:
        """기다리던 실행을 하지 않고 놓침으로 남긴다(예약 기능을 껐을 때). 돌고 있는 실행은 건드리지 않는다."""
        while self.queue:
            due = self.queue.popleft()
            self.store.update_run(due.schedule_id, due.run_id, status="missed", missed_count=1,
                                  ended_at=_iso(self.now()), note=note)

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.clock.time(), UTC)

    # --- 전체 일시 정지(2B-3) -------------------------------------------------------------
    def paused(self) -> dict[str, Any] | None:
        """사용량 소진(402) 등으로 모든 예약이 멈춰 있으면 그 상태."""
        g = self.store.read_global()
        return g if g.get("paused") else None

    def pause_all(self, sid: str, rid: str, kind: str | None) -> bool:
        """모든 예약을 사용자가 재개할 때까지 멈춘다. 이미 멈춰 있으면 아무것도 하지 않는다(알림은 한 번뿐)."""
        if self.paused():
            return False
        since = _iso(self.now())
        reason = kind or "unknown"
        self.store.write_global({"paused": True, "since": since, "reason": reason, "schedule_id": sid, "run_id": rid})
        text = (f"공급자 문제({reason})로 예약 실행이 일시 정지되어 모든 예약을 멈췄습니다. "
                "/재개로 다시 켤 때까지 예약을 실행하지 않습니다")
        if self.store.add_notice(f"paused_all:{since}", "paused_all", text, schedule_id=sid, at=since):
            self.events.append(self._event("paused_all", sid, rid, text))
        return True

    def resume_all(self) -> bool:
        """사용자가 재개한다. 멈춰 있지 않았으면 False."""
        if not self.paused():
            return False
        self.store.write_global({"paused": False, "resumed_at": _iso(self.now())})
        return True

    # --- 지금 한 번 실행(2B-4, `/예약 실행 <ID>`) -------------------------------------------------
    def run_now(self, sid: str) -> tuple[bool, str]:
        """사용자가 직접 시작한 실행을 대기열에 넣는다. (넣었는가, 안내 문구)."""
        sched = self.store.load(sid)
        if not self.store.path(sid).exists():
            return False, f"예약 {sid}을(를) 찾지 못했습니다"
        if sched.error is not None or sched.spec is None:
            return False, sched.error or "예약 파일을 읽지 못했습니다"
        if self.paused():
            return False, "모든 예약이 일시 정지되어 있습니다. /재개로 다시 켠 뒤 실행하세요"
        bad = self.store.verify(sid)
        if bad is not None:
            return False, f"{bad}. /예약 수정 {sid}로 지금 내용을 확인한 뒤 실행하세요"
        busy = (self.running is not None and self.running.schedule_id == sid) or any(
            d.schedule_id == sid for d in self.queue)
        if busy:
            return False, "같은 예약이 이미 실행 중이거나 대기 중입니다"
        if len(self.queue) >= self.max_queue:
            return False, f"대기열이 가득 찼습니다(최대 {self.max_queue}개)"
        now = self.now()
        rid = run_id(now) + "M"
        record = self._record(sched, now, "queued", trigger="manual", started_by="user_command")
        record["run_id"] = rid
        if not self.store.claim_run(sid, rid, record):
            return False, "방금 같은 시각에 이미 실행을 넣었습니다. 잠시 뒤에 다시 하세요"
        self.queue.append(Due(sid, rid, now, late=False, manual=True))
        return True, "지금 실행할 대기열에 넣었습니다. 사용자 작업이 없을 때 바로 시작합니다"

    # --- 멈춘 예약 이어하기(`/예약 이어하기 <ID>`, 웹 단추) ----------------------------------------
    @property
    def resume_enabled(self) -> bool:
        """이어하기는 multi_item.enabled 아래(새 설정 없음). 설정 화면에서 바꾸면 바로 따르도록 부를 때마다 읽는다."""
        multi = self._cfg.get("multi_item")
        return bool(multi.get("enabled", True)) if isinstance(multi, dict) else True

    def resume_stopped(self, sid: str, *, data_mode: str = "saved", extra_usd: float = 0.0) -> tuple[bool, str]:
        """사용자가 멈춘 실행을 이어 간다. (넣었는가, 안내 문구)."""
        if not self.resume_enabled:
            return False, "여러 항목·파일 이동·예약 보조(multi_item.enabled)가 꺼져 있어 이어하기를 쓰지 않습니다"
        with self._resume_lock:  # 두 화면에서 동시에 눌러도 한 번만
            sched = self.store.load(sid)
            if not self.store.path(sid).exists():
                return False, f"예약 {sid}을(를) 찾지 못했습니다"
            if sched.error is not None or sched.spec is None:
                return False, sched.error or "예약 파일을 읽지 못했습니다"
            if self.paused():
                return False, "모든 예약이 일시 정지되어 있습니다. /재개로 다시 켠 뒤 이어 가세요"
            bad = self.store.verify(sid)
            if bad is not None:
                return False, f"{bad}. /예약 수정 {sid}로 지금 내용을 확인한 뒤 이어 가세요"
            busy = (self.running is not None and self.running.schedule_id == sid) or any(
                d.schedule_id == sid for d in self.queue)
            parent = None if busy else resume.stopped_run(self.store.runs(sid))
            if busy:
                return False, "같은 예약이 이미 실행 중이거나 대기 중입니다"
            if parent is None:
                return False, "이어 갈 멈춘 실행이 없습니다"
            if len(self.queue) >= self.max_queue:
                return False, f"대기열이 가득 찼습니다(최대 {self.max_queue}개)"
            now = self.now()
            left = resume.remaining_usd(parent)
            if left + extra_usd <= 0:
                return False, ("멈춘 실행에 남은 금액이 없습니다. 이 컴퓨터에서 더할 금액을 정해 이어 가세요"
                               "(예: /예약 이어하기 " + sid + " 추가=0.5)")
            room = self.budget.ceiling(sched, now)
            if room <= 0:
                return False, "예약별 또는 전체 비용 상한에 닿아 이어 갈 수 없습니다"
            rid = run_id(now) + "R"
            record = self._record(sched, now, "queued", trigger="resume", started_by="user_command",
                                  resume_of=parent["run_id"], resume_data_mode=data_mode, resume_extra_usd=extra_usd)
            record["run_id"] = rid
            if not self.store.claim_run(sid, rid, record):
                return False, "방금 같은 시각에 이미 실행을 넣었습니다. 잠시 뒤에 다시 하세요"
            self.queue.append(Due(sid, rid, now, late=False, manual=True))
        return True, (f"이어하기를 대기열에 넣었습니다(쓸 수 있는 비용 최대 ${min(left + extra_usd, room):g}). "
                      "사용자 작업이 없을 때 바로 시작합니다")

    # --- 시작 때 정리 --------------------------------------------------------------------
    def recover(self) -> list[dict[str, Any]]:
        """프로세스 시작 때 한 번. 실행 중이던 기록은 "중단됨"(다시 실행하지 않음), 대기 중이던 기록은 놓침 규칙대로."""
        events: list[dict[str, Any]] = []
        now = self.now()
        for rec in self.store.all_runs():
            sid, rid = rec.get("schedule_id"), rec.get("run_id")
            if not isinstance(sid, str) or not isinstance(rid, str):
                continue
            if rec.get("status") == "running":
                self.store.update_run(sid, rid, status="interrupted", ended_at=_iso(now),
                                      note="실행 도중 프로세스가 멈춤. 도구 부작용이 두 번 생기지 않도록 다시 실행하지 않음")
                events.append(self._event("interrupted", sid, rid, "실행 도중 멈춰 중단됨으로 기록(다시 실행하지 않음)"))
            elif rec.get("status") == "queued" and self.enabled:
                slot = _parse(rec.get("slot"))
                if slot is not None and now - slot <= self.grace and len(self.queue) < self.max_queue:
                    self.queue.append(Due(sid, rid, slot, late=True))
                else:
                    self.store.update_run(sid, rid, status="missed", missed_count=1, ended_at=_iso(now),
                                          note="대기 중에 프로세스가 멈춰 유예 시간 안에 시작하지 못함")
                    events.append(self._event("missed", sid, rid, "1회 놓침"))
        return events

    # --- 지난 실행 시각 찾기 ----------------------------------------------------------------
    def tick(self) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        now = self.now()
        events: list[dict[str, Any]] = []
        for sched in self.store.load_all():
            if not sched.runnable or sched.expired(now):
                if self.store.read_state(sched.id).get("next"):
                    self.store.write_state(sched.id, {"next": None})  # 다시 켜면 그때부터 센다(밀린 칸으로 보지 않음)
                continue
            events.extend(self._check(sched, now))
        return events

    def _check(self, sched: Schedule, now: datetime) -> list[dict[str, Any]]:
        assert sched.spec is not None
        spec = sched.spec
        state = self.store.read_state(sched.id)
        if state.get("done"):
            return []
        nxt = _parse(state.get("next"))
        if nxt is None:
            nxt = spec.first_slot(now)
            if nxt is None:
                self.store.write_state(sched.id, {"next": None, "done": True})
                return []
            self.store.write_state(sched.id, {"next": _iso(nxt)})
        if nxt > now:
            return []
        due: list[datetime] = []
        s: datetime | None = nxt
        while s is not None and s <= now and len(due) < _MAX_COUNT:
            due.append(s)
            s = spec.next_after(s)
        while s is not None and s <= now:  # 상한을 넘은 칸은 세지 않고 지나간다
            s = spec.next_after(s)
        events: list[dict[str, Any]] = []
        last = due[-1]
        rid = run_id(last)
        delay = now - last
        if len(due) == 1 and delay <= self.grace:
            events.extend(self._enqueue(sched, last, late=delay.total_seconds() > 2 * self.tick_sec))
        else:
            count = len(due)
            label = f"{count}회 놓침" if count < _MAX_COUNT else f"{_MAX_COUNT}회 이상 놓침"
            record = self._record(sched, last, "missed", missed_count=count, first_missed=_iso(due[0]),
                                  ended_at=_iso(now))
            if self.store.claim_run(sched.id, rid, record):
                events.append(self._event("missed", sched.id, rid, label))
            if spec.kind == "once":
                self.store.set_enabled(sched.id, False)  # 사용자가 다시 정한다
        # 상태는 기록을 만든 뒤에 옮긴다(그 사이에 멈추면 같은 칸을 다시 보지만 기록이 있어 중복되지 않음)
        self.store.write_state(sched.id, {"next": _iso(s)} if s is not None else {"next": None, "done": True})
        return events

    def _record(self, sched: Schedule, slot: datetime, status: str, **extra: Any) -> dict[str, Any]:
        return {"schedule_id": sched.id, "run_id": run_id(slot), "slot": _iso(slot), "status": status, **extra}

    def _event(self, kind: str, sid: str, rid: str, text: str) -> dict[str, Any]:
        return {"kind": kind, "schedule_id": sid, "run_id": rid, "text": text}

    def _enqueue(self, sched: Schedule, slot: datetime, *, late: bool) -> list[dict[str, Any]]:
        rid = run_id(slot)
        if self.paused():  # 전체 일시 정지 중: 실행하지 않고 기록만(알림은 정지할 때 한 번 보냈다)
            self.store.claim_run(sched.id, rid, self._record(
                sched, slot, "paused", ended_at=_iso(self.now()),
                note="모든 예약이 일시 정지되어 있어 실행하지 않음(사용자가 /재개하면 다시 실행)"))
            return []
        busy = (self.running is not None and self.running.schedule_id == sched.id) or any(
            d.schedule_id == sched.id for d in self.queue)
        if busy or len(self.queue) >= self.max_queue:
            reason = "같은 예약이 아직 실행 중이거나 대기 중" if busy else f"대기열이 가득 참(최대 {self.max_queue}개)"
            if self.store.claim_run(sched.id, rid, self._record(sched, slot, "skipped", note=reason,
                                                                ended_at=_iso(self.now()))):
                return [self._event("skipped", sched.id, rid, "건너뜀: " + reason)]
            return []
        if not self.store.claim_run(sched.id, rid, self._record(sched, slot, "queued", late=late)):
            return []  # 같은 실행 칸을 이미 처리함(중복 방지)
        self.queue.append(Due(sched.id, rid, slot, late))
        return [self._event("queued", sched.id, rid, "늦게 실행됨" if late else "대기열에 들어감")]

    # --- 실행(한 번에 하나) ----------------------------------------------------------------
    def run_next(self, runner: Runner, *, user_busy: bool = False) -> dict[str, Any] | None:
        """대기열 맨 앞 하나를 실행한다. 사용자가 직접 작업 중이면(user_busy) 그 작업이 끝날 때까지 시작하지 않는다."""
        if not self.enabled or user_busy or not self.queue:
            return None
        if not self._lock.acquire(blocking=False):
            return None  # 이미 하나가 실행 중
        try:
            due = self.queue.popleft()
            sched = self.store.load(due.schedule_id)
            now = self.now()
            usable = (sched.error is None and sched.spec is not None) if due.manual else (
                sched.runnable and not sched.expired(now))
            if not usable:
                return self.store.update_run(due.schedule_id, due.run_id, status="skipped", ended_at=_iso(now),
                                             note="예약이 꺼졌거나 파일을 읽지 못함")
            if self.paused():
                return self.store.update_run(due.schedule_id, due.run_id, status="paused", ended_at=_iso(now),
                                             note="모든 예약이 일시 정지되어 있어 실행하지 않음")
            bad = self.store.verify(sched.id)
            if bad is not None:  # 예약 파일 조작(위협 표): 실행하지 않고 알림(같은 파일 내용에는 한 번)
                text = f"{bad}. 실행하지 않았습니다. 직접 고쳤다면 /예약 수정 {sched.id}로 지금 내용을 확인해 다시 저장하세요"
                key = f"tampered:{sched.id}:{self.store.file_hash(sched.id)}"
                if self.store.add_notice(key, "tampered", text, schedule_id=sched.id, at=_iso(now)):
                    self.events.append(self._event("tampered", sched.id, due.run_id, text))
                return self.store.update_run(due.schedule_id, due.run_id, status="skipped", ended_at=_iso(now),
                                             note=text, tampered=True, notice_sent=True)
            block = self.budget.check(sched, now)
            if block is not None:  # 예약별·전체 비용 상한: 이후 실행을 건너뛰고 알림(기간마다 한 번)
                if self.store.add_notice(block.key, "limit", block.text, schedule_id=sched.id, at=_iso(now)):
                    self.events.append(self._event("limit", sched.id, due.run_id, block.text))
                return self.store.update_run(due.schedule_id, due.run_id, status="skipped", ended_at=_iso(now),
                                             note=block.text, limit=block.code)
            if not Path(sched.workdir).expanduser().is_dir():
                return self.store.update_run(due.schedule_id, due.run_id, status="skipped", ended_at=_iso(now),
                                             note="작업 폴더를 찾지 못했습니다")
            record = self.store.update_run(due.schedule_id, due.run_id, status="running", started_at=_iso(now))
            self.running = due
            try:
                status = runner(sched, record)
            except Exception as exc:  # 실행이 어떻게 실패해도 스케줄러는 계속 돈다
                status = "error"
                record["error"] = type(exc).__name__
            finally:
                self.running = None
            if status not in FINAL:
                status = "error"
            if sched.spec is not None and sched.spec.kind == "once" and not due.manual:
                self.store.set_enabled(sched.id, False)  # 한 번 예약은 끝나면 꺼진다(삭제는 사용자가)
            final = self.store.update_run(due.schedule_id, due.run_id, status=status, ended_at=_iso(self.now()),
                                          **({"error": record["error"]} if "error" in record else {}))
            self._after_run(sched, due, final)
            return final
        finally:
            self._lock.release()

    def _after_run(self, sched: Schedule, due: Due, final: dict[str, Any]) -> None:
        """일시 정지면 모든 예약을 멈추고, 연속 실패가 상한에 닿으면 그 예약을 끈다(다시 켜는 것은 사용자)."""
        status = final.get("status")
        if status == "paused":
            kind = final.get("pause_kind")
            self.pause_all(sched.id, due.run_id, kind if isinstance(kind, str) else None)
            return
        failures = consecutive_failures(self.store.runs(sched.id))
        if failures >= self.fail_cap and self.store.load(sched.id).enabled:
            self.store.set_enabled(sched.id, False)
            final.update(self.store.update_run(due.schedule_id, due.run_id, auto_disabled=True))
            text = f"연속 {failures}회 실패(오류·승인 필요로 멈춤. 한도 중지는 세지 않음)해 예약을 자동으로 껐습니다. 다시 켜는 것은 사용자가 합니다"
            if self.store.add_notice(f"auto_disabled:{sched.id}:{due.run_id}", "auto_disabled", text,
                                     schedule_id=sched.id, at=_iso(self.now())):
                self.events.append(self._event("auto_disabled", sched.id, due.run_id, text))
