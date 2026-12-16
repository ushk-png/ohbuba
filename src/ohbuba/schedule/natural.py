"""말로 한 예약 시각을 코드가 계산한다(Rev 2.4 N4).

모델은 "30분 뒤", "내일 09:00", "매주 월 10:00"를 `when_*` 구조화 값으로만 낸다. 실제 시각은 이 모듈이 서버의 현재 시각과
예약의 시간대(기본 Asia/Seoul)로 계산한다. 모델에게 "지금 몇 시인지"를 묻지 않고 시각을 고정 앞부분에 넣지 않는다.
애매하거나 이미 지난 시각은 추측하지 않고 `NeedInfo`로 되묻는다.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from ohbuba.schedule.spec import zone

ASK_TIME = "몇 시로 할까요? (예: 오전 9시, 18:30)"
HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
RELATIVE_DAYS = {"today": 0, "tomorrow": 1, "day_after_tomorrow": 2}
WEEKDAY_KO = {"mon": "월", "tue": "화", "wed": "수", "thu": "목", "fri": "금", "sat": "토", "sun": "일"}
MIN_EVERY_MIN = 30


class NeedInfo(Exception):
    """시각을 정하지 못해 사용자에게 한 줄로 되물어야 한다."""

    def __init__(self, question: str) -> None:
        super().__init__(question)
        self.question = question


def _time(args: dict[str, Any]) -> str:
    raw = str(args.get("time") or "").strip()
    m = HHMM.match(raw)
    if not m:
        raise NeedInfo(ASK_TIME)
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def compute(args: dict[str, Any], now: datetime, tz_name: str) -> tuple[str, str]:
    """(예약 일정 문장, 사람이 읽는 이해 요약)을 돌려준다. now는 시간대가 붙은 현재 시각."""
    tz = zone(tz_name)
    local = now.astimezone(tz)
    kind = args.get("when_kind")
    if kind == "unclear" or not kind:
        raise NeedInfo(str(args.get("question") or "").strip() or ASK_TIME)
    if kind == "after_minutes":
        minutes = args.get("minutes")
        if not isinstance(minutes, int) or minutes < 1:
            raise NeedInfo("몇 분 뒤로 할까요?")
        target = (local + timedelta(minutes=minutes, seconds=59)).replace(second=0, microsecond=0)
        return (f"한 번 {target:%Y-%m-%d %H:%M}", f"지금부터 {minutes}분 뒤({target:%Y-%m-%d %H:%M})에 한 번")
    if kind == "at":
        hhmm = _time(args)
        word = str(args.get("date") or "").strip()
        if word in RELATIVE_DAYS:
            day = local.date() + timedelta(days=RELATIVE_DAYS[word])
        else:
            try:
                day = date.fromisoformat(word)
            except ValueError:
                raise NeedInfo("며칠로 할까요? (예: 내일, 12월 20일)") from None
        target = datetime.combine(day, datetime.strptime(hhmm, "%H:%M").time())
        if target <= local.replace(tzinfo=None):
            raise NeedInfo(f"{target:%Y-%m-%d %H:%M}은 이미 지난 시각입니다. 언제로 할까요?")
        return (f"한 번 {target:%Y-%m-%d %H:%M}", f"{target:%Y-%m-%d %H:%M}에 한 번")
    if kind == "daily":
        hhmm = _time(args)
        return f"매일 {hhmm}", f"매일 {hhmm}"
    if kind == "weekdays":
        hhmm = _time(args)
        return f"평일 {hhmm}", f"평일(월~금) {hhmm}"
    if kind == "weekly":
        day = str(args.get("weekday") or "")
        if day not in WEEKDAY_KO:
            raise NeedInfo("무슨 요일로 할까요?")
        hhmm = _time(args)
        return f"매주 {day} {hhmm}", f"매주 {WEEKDAY_KO[day]}요일 {hhmm}"
    if kind == "every_minutes":
        minutes = args.get("minutes")
        if not isinstance(minutes, int) or minutes < MIN_EVERY_MIN:
            raise NeedInfo(f"반복 간격은 {MIN_EVERY_MIN}분 이상이어야 합니다. 얼마마다 할까요?")
        return f"{minutes}분마다", f"{minutes}분마다 반복"
    raise NeedInfo(ASK_TIME)
