"""예약을 사람에게 보이는 말로 바꾼다(2B-4): 일정 문장 해석, 일정 설명, 다음 3회 시각, 확인 카드, 결과 한 줄.

확인 카드는 이름, 지시문 전문, 일정과 다음 3회 시각, 상한, 최악의 경우 한 달 비용, 승인 범위, 기억 사용, 알림을 보여 준다
(설계 2-B 무인 실행 안전 규칙 2). 승인 범위의 되돌릴 수 없음·외부 전송·서버·시스템 명령은 빼지 않고 그대로 보이되,
예약 실행에서는 하지 않는다(준비만 하고 멈춤, 2B-2)는 표시를 붙인다.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from ohbuba.safety.scope import label
from ohbuba.safety.secrets import redact
from ohbuba.schedule.limits import worst_month_usd
from ohbuba.schedule.spec import DAYS, ScheduleError, zone

WEEKDAY_KO = "월화수목금토일"
_DAY_WORDS = {**{d: d for d in DAYS}, **{WEEKDAY_KO[i]: DAYS[i] for i in range(7)},
              **{WEEKDAY_KO[i] + "요일": DAYS[i] for i in range(7)}}
NEVER_UNATTENDED = ("irreversible", "external", "system")  # schedule.unattended.NEVER_UNATTENDED와 같은 값
NEVER_NOTE = "예약 실행에서는 하지 않음(허용해도 준비만 하고 멈춤)"
SCOPE_EXPLAIN = {"read": "읽기", "reversible": "되돌릴 수 있는 수정",
                 "config": "설정 변경(보호 항목이라 예약 실행에서는 확인 없이 하지 않음)"}
STATUS_ICON = {"completed": "✅", "limit_stopped": "⏹", "approval_stopped": "✋", "error": "❌", "paused": "⏸",
               "missed": "⏭", "interrupted": "⚠", "skipped": "⏭"}
_UNIT_KO = {"m": "분", "h": "시간", "d": "일"}


def parse_schedule_text(text: str, *, allow_cron: bool = False) -> dict[str, Any]:
    """일정 문장 하나를 예약 파일의 schedule 값으로 바꾼다.

    매일 09:00 / daily 09:00, 평일 18:30 / weekdays 18:30, 매주 월 10:00 / weekly mon 10:00,
    6시간마다 / 30분마다 / every 6h, 한 번 2026-12-20 09:00 / once 2026-12-20T09:00, cron 0 9 * * 1-5(사용자 명령만)."""
    t = " ".join(str(text or "").split())
    if not t:
        raise ScheduleError("일정이 비어 있습니다(예: 매일 09:00)")
    low = t.lower()
    m = re.fullmatch(r"(?:매일|daily)\s+(\d{1,2}:\d{2})", low)
    if m:
        return {"daily": m.group(1).zfill(5)}
    m = re.fullmatch(r"(?:평일|weekdays)\s+(\d{1,2}:\d{2})", low)
    if m:
        return {"weekdays": m.group(1).zfill(5)}
    m = re.fullmatch(r"(?:매주|weekly)\s+(\S+)\s+(\d{1,2}:\d{2})", low)
    if m:
        day = _DAY_WORDS.get(m.group(1)) or _DAY_WORDS.get(m.group(1)[:3])
        if day is None:
            raise ScheduleError(f"요일을 알아보지 못했습니다: {m.group(1)!r}(월~일 또는 mon~sun)")
        return {"weekly": {"day": day, "at": m.group(2).zfill(5)}}
    m = re.fullmatch(r"(\d+)\s*(분|시간|일)\s*마다", low)
    if m:
        unit = {"분": "m", "시간": "h", "일": "d"}[m.group(2)]
        return {"every": f"{m.group(1)}{unit}"}
    m = re.fullmatch(r"every\s+(\d+\s*[mhd])", low)
    if m:
        return {"every": m.group(1).replace(" ", "")}
    m = re.fullmatch(r"(?:한\s*번|once)\s+(\d{4}-\d{2}-\d{2})[t ](\d{1,2}:\d{2})", low)
    if m:
        return {"once": f"{m.group(1)}T{m.group(2).zfill(5)}"}
    m = re.fullmatch(r"cron\s+(.+)", t, flags=re.IGNORECASE)
    if m:
        if not allow_cron:
            raise ScheduleError("cron 표현은 사용자가 /예약 수정으로 직접 입력할 때만 씁니다")
        return {"cron": m.group(1)}
    raise ScheduleError(
        f"일정을 알아보지 못했습니다: {t!r}. 예: 매일 09:00, 평일 18:30, 매주 월 10:00, 6시간마다, 한 번 2026-12-20 09:00")


def describe(schedule: Any) -> str:
    if not isinstance(schedule, dict) or len(schedule) != 1:
        return str(schedule)
    (kind, value), = schedule.items()
    if kind == "daily":
        return f"매일 {value}"
    if kind == "weekdays":
        return f"평일 {value}"
    if kind == "weekly" and isinstance(value, dict):
        day = str(value.get("day", ""))[:3].lower()
        ko = WEEKDAY_KO[DAYS.index(day)] if day in DAYS else day
        return f"매주 {ko}요일 {value.get('at')}"
    if kind == "every":
        m = re.fullmatch(r"\s*(\d+)\s*([mhd])\s*", str(value))
        return f"{m.group(1)}{_UNIT_KO[m.group(2)]}마다" if m else f"{value}마다"
    if kind == "once":
        return f"한 번 {str(value).replace('T', ' ')}"
    return f"{kind} {value}"


def local(t: datetime, tz_name: str) -> str:
    lt = t.astimezone(zone(tz_name))
    return f"{lt:%Y-%m-%d}({WEEKDAY_KO[lt.weekday()]}) {lt:%H:%M}"


def next_three(sched: Any, now: datetime) -> list[str]:
    spec = sched.spec
    if spec is None:
        return []
    first = spec.first_slot(now)
    if first is None:
        return []
    slots = [first, *spec.next_runs(first, 2)]
    return [local(s, sched.timezone) + (" (이미 지난 시각: 유예 안이면 한 번 실행, 넘으면 놓침)" if s <= now else "")
            for s in slots]


def scope_lines(scopes: list[str]) -> list[str]:
    out = []
    for s in scopes:
        name = SCOPE_EXPLAIN.get(s) or label(s)
        out.append(f"{s}({name})" + (f" ⚠ {NEVER_NOTE}" if s in NEVER_UNATTENDED else ""))
    return out


def _usd(value: Any) -> str:
    return "$" + f"{float(value):g}"


def _skill_label(name: str) -> str:
    """예약 카드용: 스킬 이름과 지금 승인된 버전(없거나 꺼졌으면 그렇게 적는다)."""
    try:
        from ohbuba.config import ohbuba_home
        from ohbuba.skills.store import SkillStore

        item = SkillStore(ohbuba_home()).entry(name)
    except Exception:
        item = None
    if item is None:
        return f"{name}(승인된 스킬 없음)"
    state = "" if item.get("enabled") and item.get("status") != "mismatch" else ", 꺼짐"
    return f"{name} v{item.get('version')}{state}"


def _tool_label(name: str) -> str:
    """예약 카드용: 도구 이름과 지금 승인된 버전·실효 위험(없거나 꺼졌으면 그렇게 적는다)."""
    try:
        from ohbuba.config import ohbuba_home
        from ohbuba.skills.toolstore import ToolStore

        item = ToolStore(ohbuba_home()).entry(name)
    except Exception:
        item = None
    if item is None:
        return f"{name}(승인된 도구 없음)"
    state = "" if item.get("enabled") and item.get("status") != "mismatch" else ", 꺼짐"
    risk = item.get("risk")
    return f"{name} v{item.get('version')}" + (f", 위험 {risk}" if risk else "") + state


def render_card(sched: Any, cfg: dict[str, Any], now: datetime, *, created_by: str | None = None,
                notes: list[str] | None = None) -> str:
    """확인 카드 본문(카드의 명령 전문 자리에 그대로 들어간다)."""
    lim = sched.limits or {}
    worst = worst_month_usd(sched, cfg, now)
    times = next_three(sched, now)
    lines = [
        f"예약 이름: {sched.name}  (ID {sched.id})",
        f"일정: {describe(sched.schedule)}  · 시간대 {sched.timezone}",
        "다음 3회: " + (" / ".join(times) if times else "앞으로 실행할 시각이 없습니다"),
        f"작업 폴더: {sched.workdir}",
        "지시문(실행마다 이 문장 그대로, 저장 뒤 모델이 고칠 수 없음):",
        *[f"  {ln}" for ln in str(sched.prompt).splitlines() or [""]],
        f"1회 상한: {float(lim.get('max_minutes', 15)):g}분 · {_usd(lim.get('max_cost_usd', 1.0))} · "
        f"{int(lim.get('max_steps', 40))}단계",
        f"비용 상한: 예약별 하루 {_usd(worst['per_schedule_daily_usd'])} · 월 {_usd(worst['per_schedule_monthly_usd'])}",
        f"최악의 경우 한 달 비용: {_usd(worst['worst_month_usd'])} (앞으로 30일 {worst['runs']}회 × 1회 "
        f"{_usd(worst['per_run_usd'])}, 예약별 하루·월 상한으로 자름)",
        "승인 범위(확인 없이 할 수 있는 일): " + ", ".join(scope_lines(list(sched.approval_scope or []))),
        f"범위 밖의 일이 필요할 때: {sched.on_approval_needed}",
        "기억: " + ("읽기만(저장·수정·삭제 안 함)" if sched.memory == "read" else "사용 안 함"),
        f"알림: {sched.notify}",
    ]
    skills = list(getattr(sched, "skills", None) or [])
    if skills:
        lines.append("스킬(이 예약에서만 씀): " + ", ".join(_skill_label(n) for n in skills))
    tools = list(getattr(sched, "tools", None) or [])
    if tools:
        lines.append("도구(이 예약에서만 씀, schedule_ok이고 승인 범위 안의 것만 실행): "
                     + ", ".join(_tool_label(n) for n in tools))
    if sched.expires:
        lines.append(f"만료: {sched.expires}")
    if created_by:
        lines.append(f"만든 경로: {created_by}")
    if any(s in NEVER_UNATTENDED for s in sched.approval_scope or []):
        lines.append("⚠ 되돌릴 수 없음·외부 전송·서버·시스템 명령은 승인 범위에 있어도 예약 실행에서 하지 않습니다. "
                     "필요해지면 준비만 하고 멈춥니다(실행은 사용자가 채팅에서 직접 지시)")
    for w in sched.warnings:
        lines.append(f"⚠ {w}")
    lines += [f"⚠ {n}" for n in notes or []]
    return redact("\n".join(lines))


def _first_line(text: Any, limit: int = 80) -> str:
    for ln in str(text or "").splitlines():
        ln = " ".join(ln.split())
        if ln:
            return ln if len(ln) <= limit else ln[: limit - 1] + "…"
    return ""


def skipped_count(record: dict[str, Any]) -> int:
    """A2 6.3: 실행 중에 승인 범위 밖이라 건너뛴 일의 수."""
    items = record.get("approvals")
    return sum(1 for a in items if isinstance(a, dict) and a.get("result") == "skipped") if isinstance(items, list) else 0


def one_line(name: str, record: dict[str, Any], labels: dict[str, str]) -> str:
    """결과 한 줄(알림·목록·Telegram). 본문 전체는 넣지 않는다. 비밀 값은 가린다."""
    status = str(record.get("status"))
    head = f"{STATUS_ICON.get(status, '•')} [예약] {name}: {labels.get(status, status)}"
    if record.get("late"):
        head += "(늦게 실행됨)"
    if status == "missed" and isinstance(record.get("missed_count"), int):
        head += f" {record['missed_count']}회"
    if skipped_count(record):
        head += f"(건너뛴 일 {skipped_count(record)}건)"
    detail = ""
    if status == "limit_stopped":
        head = head.replace(labels.get(status, status), "한도로 중지됨", 1)
        detail = str(record.get("limit_note") or "")
    elif status == "completed":
        detail = _first_line(record.get("result"))
    elif record.get("stop_reason"):
        detail = _first_line(record.get("stop_reason"))
    elif record.get("note"):
        detail = _first_line(record.get("note"))
    elif record.get("error"):
        detail = str(record.get("error"))
    cost = record.get("cost_usd")
    tail = f" ({_usd(round(cost, 2))})" if isinstance(cost, (int, float)) and cost > 0 else ""
    line = head + (f" · {detail}" if detail else "") + tail
    return redact(" ".join(line.split()))


def now_utc(clock: Any) -> datetime:
    return datetime.fromtimestamp(clock.time(), UTC)
