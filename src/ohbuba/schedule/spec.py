"""예약 일정 표현과 다음 실행 시각 계산(2B-1).

일정 표현은 여섯 가지 중 하나다(설계 2-B "예약 정의"):

    once: 2026-12-20T09:00          한 번(예약의 시간대 기준 벽시계 시각)
    daily: "09:00"                  매일
    weekdays: "18:30"               평일(월~금)
    weekly: {day: mon, at: "10:00"} 매주
    every: 6h                       일정 간격(최소 30분, 단위 m·h·d)
    cron: "0 9 * * 1-5"             고급(분 시 일 월 요일, 5칸)

시각은 모두 시간대가 붙은 datetime으로 다룬다. 벽시계 시각이 서머타임 전환으로 없거나 두 번 생기면 fold=0 쪽 한 순간으로
정하므로(겹친 시각은 첫 번째, 없는 시각은 전환 뒤로 밀림) 같은 칸이 두 번 실행되지 않는다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

KINDS = ("once", "daily", "weekdays", "weekly", "every", "cron")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_EVERY = re.compile(r"^\s*(\d+)\s*([mhd])\s*$")
_UNIT_MIN = {"m": 1, "h": 60, "d": 1440}
_SEARCH_DAYS = 366 * 8  # cron이 이 안에 맞는 날이 없으면(예: 2월 30일) 실행 시각이 없다고 본다


class ScheduleError(ValueError):
    """일정 표현이나 예약 정의가 틀림. 메시지는 사용자에게 그대로 보여 준다."""


def zone(name: Any) -> ZoneInfo:
    if not isinstance(name, str) or not name.strip():
        raise ScheduleError(f"시간대가 올바르지 않습니다: {name!r}(예: Asia/Seoul)")
    try:
        return ZoneInfo(name.strip())
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ScheduleError(f"모르는 시간대입니다: {name!r}(IANA 이름, 예: Asia/Seoul)") from exc


def _hhmm(value: Any, field: str) -> time:
    if isinstance(value, int) and not isinstance(value, bool):
        raise ScheduleError(f"{field} 시각은 따옴표로 감싸 주세요(예: \"09:00\"). YAML이 숫자로 읽었습니다: {value!r}")
    m = _HHMM.match(str(value).strip()) if isinstance(value, str) else None
    if not m:
        raise ScheduleError(f"{field} 시각이 올바르지 않습니다: {value!r}(HH:MM, 예: \"09:00\")")
    return time(int(m.group(1)), int(m.group(2)))


def _once(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None, second=0, microsecond=0)
    if isinstance(value, date):
        raise ScheduleError(f"한 번 예약에는 시각까지 적어 주세요: {value}(예: 2026-12-20T09:00)")
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace(" ", "T", 1))
        except ValueError:
            parsed = None
        if parsed is not None and "T" in value.strip().replace(" ", "T", 1):
            if parsed.tzinfo is not None:
                raise ScheduleError("한 번 예약 시각에는 시간대를 붙이지 말고 timezone 필드를 쓰세요")
            return parsed.replace(second=0, microsecond=0)
    raise ScheduleError(f"한 번 예약 시각이 올바르지 않습니다: {value!r}(예: 2026-12-20T09:00)")


def _every_minutes(value: Any, min_interval_min: int) -> int:
    m = _EVERY.match(value) if isinstance(value, str) else None
    if not m:
        raise ScheduleError(f"간격이 올바르지 않습니다: {value!r}(예: 30m, 6h, 1d)")
    minutes = int(m.group(1)) * _UNIT_MIN[m.group(2)]
    if minutes < min_interval_min:
        raise ScheduleError(f"간격은 최소 {min_interval_min}분입니다: {value!r}")
    return minutes


def _cron_field(text: str, lo: int, hi: int, field: str) -> frozenset[int]:
    out: set[int] = set()
    for part in text.split(","):
        base, _, step_s = part.partition("/")
        try:
            step = int(step_s) if step_s else 1
            if base == "*":
                start, end = lo, hi
            elif "-" in base:
                a, b = base.split("-", 1)
                start, end = int(a), int(b)
            else:
                start = end = int(base)
                if step_s:
                    end = hi
        except ValueError as exc:
            raise ScheduleError(f"cron {field} 칸이 올바르지 않습니다: {text!r}") from exc
        if step < 1 or start < lo or end > hi or start > end:
            raise ScheduleError(f"cron {field} 칸이 범위를 벗어났습니다: {text!r}({lo}~{hi})")
        out.update(range(start, end + 1, step))
    return frozenset(out)


@dataclass(frozen=True)
class _Cron:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0=월 … 6=일 (datetime.weekday)
    day_any: bool
    weekday_any: bool

    def day_matches(self, d: date) -> bool:
        if d.month not in self.months:
            return False
        dom, dow = d.day in self.days, d.weekday() in self.weekdays
        if self.day_any or self.weekday_any:  # 한쪽이 *이면 다른 쪽만 본다(표준 cron 규칙)
            return dom and dow
        return dom or dow


def _cron(value: Any) -> _Cron:
    fields = value.split() if isinstance(value, str) else []
    if len(fields) != 5:
        raise ScheduleError(f"cron은 다섯 칸(분 시 일 월 요일)이어야 합니다: {value!r}")
    mi, ho, dom, mo, dow = fields
    for number, name in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat")):
        dow = dow.lower().replace(name, str(number))  # 요일 이름도 받는다(0=일요일)
    raw_dow = _cron_field(dow, 0, 7, "요일")
    return _Cron(_cron_field(mi, 0, 59, "분"), _cron_field(ho, 0, 23, "시"), _cron_field(dom, 1, 31, "일"),
                 _cron_field(mo, 1, 12, "월"), frozenset((d - 1) % 7 for d in raw_dow),
                 dom == "*", dow == "*")


@dataclass(frozen=True)
class Spec:
    """한 예약의 일정. next_after(t)는 t보다 뒤인 첫 실행 시각(UTC)을 돌려주고, 없으면 None."""

    kind: str
    raw: Any
    tz: ZoneInfo
    at: time | None = None
    weekday_set: frozenset[int] = frozenset()
    once_at: datetime | None = None
    every_min: int = 0
    cron: _Cron | None = None

    def _local(self, d: date, t: time) -> datetime:
        return datetime.combine(d, t, tzinfo=self.tz)  # fold=0: 겹친 시각은 첫 번째, 없는 시각은 뒤로

    def next_after(self, after: datetime) -> datetime | None:
        after = after.astimezone(UTC)
        if self.kind == "once":
            assert self.once_at is not None
            slot = self.once_at.replace(tzinfo=self.tz).astimezone(UTC)
            return slot if slot > after else None
        if self.kind == "every":
            return after + timedelta(minutes=self.every_min)
        local = after.astimezone(self.tz)
        if self.kind == "cron":
            assert self.cron is not None
            c = self.cron
            for offset in range(_SEARCH_DAYS):
                d = local.date() + timedelta(days=offset)
                if not c.day_matches(d):
                    continue
                for h in sorted(c.hours):
                    for mi in sorted(c.minutes):
                        slot = self._local(d, time(h, mi)).astimezone(UTC)
                        if slot > after:
                            return slot
            return None
        assert self.at is not None
        for offset in range(8):
            d = local.date() + timedelta(days=offset)
            if d.weekday() in self.weekday_set:
                slot = self._local(d, self.at).astimezone(UTC)
                if slot > after:
                    return slot
        return None

    def next_runs(self, after: datetime, n: int = 3) -> list[datetime]:
        """확인 카드의 "다음 n회 실행 시각"."""
        out: list[datetime] = []
        t: datetime | None = after
        while t is not None and len(out) < n:
            t = self.next_after(t)
            if t is not None:
                out.append(t)
        return out

    def first_slot(self, now: datetime) -> datetime | None:
        """상태가 없는 예약(새로 만든 예약)의 첫 실행 시각. 한 번 예약은 이미 지난 시각이어도 그 시각을 돌려준다
        (놓침·유예 규칙이 처리한다). 나머지는 지금 뒤의 첫 시각."""
        if self.kind == "once":
            assert self.once_at is not None
            return self.once_at.replace(tzinfo=self.tz).astimezone(UTC)
        return self.next_after(now)


def parse(schedule: Any, timezone: Any = "Asia/Seoul", *, min_interval_min: int = 30) -> Spec:
    if not isinstance(schedule, dict) or len(schedule) != 1:
        raise ScheduleError(f"schedule에는 {', '.join(KINDS)} 중 하나만 적습니다: {schedule!r}")
    (kind, value), = schedule.items()
    tz = zone(timezone)
    if kind == "once":
        return Spec(kind, value, tz, once_at=_once(value))
    if kind == "daily":
        return Spec(kind, value, tz, at=_hhmm(value, "매일"), weekday_set=frozenset(range(7)))
    if kind == "weekdays":
        return Spec(kind, value, tz, at=_hhmm(value, "평일"), weekday_set=frozenset(range(5)))
    if kind == "weekly":
        if not isinstance(value, dict) or set(value) != {"day", "at"}:
            raise ScheduleError(f"매주 예약은 {{day: mon, at: \"10:00\"}} 형태입니다: {value!r}")
        day = str(value["day"]).strip().lower()[:3]
        if day not in DAYS:
            raise ScheduleError(f"요일이 올바르지 않습니다: {value['day']!r}({', '.join(DAYS)})")
        return Spec(kind, value, tz, at=_hhmm(value["at"], "매주"), weekday_set=frozenset({DAYS.index(day)}))
    if kind == "every":
        return Spec(kind, value, tz, every_min=_every_minutes(value, min_interval_min))
    if kind == "cron":
        return Spec(kind, value, tz, cron=_cron(value))
    raise ScheduleError(f"모르는 일정 종류입니다: {kind!r}({', '.join(KINDS)})")
