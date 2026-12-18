"""ohbuba doctor의 예약 점검(2B-5): 예약 실행기 동작 여부, 예약 파일 형식, 실패가 많은 예약.

결과는 (수준, 이름, 내용, 조치) 목록이고 수준은 ok | warn | fail(memory_checks와 같은 모양).
읽기만 한다(파일을 고치거나 예약을 켜고 끄지 않음).
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ohbuba.schedule.limits import consecutive_failures
from ohbuba.schedule.scheduler import FINAL, host_note
from ohbuba.schedule.store import ScheduleStore

SERVICE_ID = "_service"  # state/_service.json: 예약 루프가 tick마다 남기는 표시(예약 ID는 밑줄로 시작할 수 없음)
FAIL_STATUSES = ("error", "limit_stopped", "approval_stopped")
RECENT_RUNS = 10
MANY_FAILURES = 3  # 최근 10회 중 이만큼 실패하면 경고
UNSENT_NOTICE_HOURS = 24


def mark_alive(store: ScheduleStore, now: datetime, tick_sec: float) -> None:
    store.write_state(SERVICE_ID, {"at": now.isoformat(), "pid": os.getpid(), "tick_sec": tick_sec, "running": True})


def mark_stopped(store: ScheduleStore, now: datetime) -> None:
    data = store.read_state(SERVICE_ID)
    data.update(running=False, stopped_at=now.isoformat())
    store.write_state(SERVICE_ID, data)


def _parse(text: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def service_state(store: ScheduleStore, now: datetime) -> tuple[bool, str]:
    """(동작 중인가, 설명). 마지막 표시가 tick 3번(최소 2분) 안이면 동작 중으로 본다."""
    data = store.read_state(SERVICE_ID)
    at = _parse(data.get("at")) if data.get("at") else None
    if at is None:
        return False, "예약 실행기가 아직 한 번도 돌지 않았습니다"
    if data.get("running") is False:
        return False, "예약 실행기가 꺼져 있습니다(웹 서버가 종료됨)"
    try:
        tick = float(data.get("tick_sec") or 30)
    except (TypeError, ValueError):
        tick = 30.0
    age = (now - at).total_seconds()
    if age <= max(120.0, 3 * tick):
        return True, "예약 실행기가 동작 중입니다"
    mins = int(age // 60)
    return False, f"예약 실행기의 마지막 동작이 {mins}분 전입니다(꺼졌거나 멈춤)"


def schedule_checks(home: Path, raw: dict[str, Any], *, now: datetime | None = None) -> list[tuple[str, str, str, str]]:
    now = now or datetime.now(UTC)
    s_cfg = raw.get("schedule") if isinstance(raw.get("schedule"), dict) else {}
    store = ScheduleStore(home, raw)
    out: list[tuple[str, str, str, str]] = []
    items = store.load_all() if store.root.is_dir() else []
    enabled = bool(s_cfg.get("enabled", False))
    if not enabled:
        if items:
            out.append(("warn", "예약", f"예약 {len(items)}개가 있지만 예약 기능이 꺼져 있어 실행되지 않습니다",
                        "설정 > 도구와 예약 > 예약 작업 사용을 켜세요(schedule.enabled: true)"))
        else:
            out.append(("ok", "예약", "꺼져 있음(schedule.enabled: false)", ""))
            return out
    else:
        alive, text = service_state(store, now)
        note = host_note() or ""
        if alive:
            out.append(("ok", "예약 실행기", text, ""))
        else:
            hint = "ohbuba web을 켜 두거나 ohbuba service install로 서비스로 등록하세요"
            if sys.platform == "darwin":
                hint = "ohbuba service status로 확인하고, 꺼져 있으면 ohbuba service start"
            out.append(("warn", "예약 실행기", text + (f". {note}" if note else ""), hint))
    if store.read_global().get("paused"):
        out.append(("warn", "예약 전체 정지", "모든 예약이 일시 정지되어 있습니다(사용량 소진 등)", "/재개로 다시 켭니다"))
    if not items:
        out.append(("ok", "예약 파일", "예약이 없습니다", ""))
        return out
    broken = [s for s in items if s.error is not None]
    warned = [s for s in items if s.error is None and s.warnings]
    unverified = [(s.id, why) for s in items if s.error is None and (why := store.verify(s.id)) is not None]
    for s in broken:
        out.append(("fail", "예약 파일 형식", f"{s.id}: {s.error}", f"~/.ohbuba/schedules/{s.id}.yaml을 고치거나 지우세요"))
    for s in warned:
        out.append(("warn", "예약 파일 형식", f"{s.id}: " + "; ".join(s.warnings[:3]), "값을 고치지 않으면 기본값으로 동작합니다"))
    for sid, why in unverified:
        out.append(("warn", "예약 파일 확인", f"{sid}: {why}. 확인할 때까지 실행되지 않습니다",
                    f"웹 화면 예약 탭의 '파일 확인' 또는 /예약 수정 {sid}"))
    from ohbuba.schedule.nongit import NONGIT_WARNING, edits_unrecoverable

    for s in items:
        if s.error is None and s.runnable and edits_unrecoverable(s) and not s.nongit_edit_confirmed:
            out.append(("warn", "비git 폴더의 파일 수정", f"{s.id}: {NONGIT_WARNING}. 확인 기록이 없어 실행 때 읽기만 합니다",
                        f"웹 화면 예약 탭에서 수정해 확인하거나 범위를 '읽기만'으로 바꾸세요(/예약 수정 {s.id} 범위=read)"))
    if not broken and not warned:
        out.append(("ok", "예약 파일 형식", f"예약 {len(items)}개, 형식과 값이 맞음", ""))
    cap = int(s_cfg.get("max_schedules", 20))
    on = sum(1 for s in items if s.runnable)
    if on > cap:
        out.append(("warn", "켜진 예약 수", f"{on}개로 상한 {cap}개를 넘습니다", "몇 개를 끄세요"))
    many = []
    for s in items:
        runs = store.runs(s.id)
        done = [r for r in runs if r.get("status") in FINAL][-RECENT_RUNS:]
        fails = sum(1 for r in done if r.get("status") in FAIL_STATUSES)
        streak = consecutive_failures(runs)
        auto_off = bool(done and done[-1].get("auto_disabled"))
        if auto_off or streak >= 2 or fails >= MANY_FAILURES:
            what = f"최근 {len(done)}회 중 실패 {fails}회, 연속 실패 {streak}회" + (", 자동으로 꺼짐" if auto_off else "")
            many.append(s.id)
            out.append(("warn", "실패가 많은 예약", f"{s.id}: {what}",
                        f"웹 화면 예약 탭의 기록이나 /예약 기록 {s.id}로 이유를 보고 지시문·상한을 고치세요"))
    if not many:
        out.append(("ok", "실패가 많은 예약", "없음", ""))
    stale = []
    for n in store.notices():
        if n.get("delivered"):
            continue
        at = _parse(n.get("at")) if n.get("at") else None
        if at is not None and (now - at).total_seconds() > UNSENT_NOTICE_HOURS * 3600:
            stale.append(n)
    if stale:
        out.append(("warn", "예약 알림", f"하루 넘게 보내지 못한 알림이 {len(stale)}건 있습니다",
                    "웹 화면을 열거나 Telegram 연결을 확인하세요"))
    if os.name == "posix" and store.root.is_dir() and store.root.stat().st_mode & 0o077:
        out.append(("warn", "예약 폴더 권한", "다른 사용자가 열 수 있는 권한이 있습니다", "chmod 700 ~/.ohbuba/schedules"))
    return out
