"""예약 상한과 자동 정지(2B-3): 예약별·전체 비용 상한, 1회 비용 허용량, 연속 실패 세기, 한 달 최악 비용.

상한은 세 겹이다(설계 2-B "시간과 비용 상한"). 어느 하나라도 닿으면 그 실행은 안전한 지점에서 멈춘다.

- 1회 실행: 시간(limits.max_minutes), 비용(limits.max_cost_usd), 단계 수(limits.max_steps)
- 예약별: 하루 비용(per_schedule_daily_usd), 월 비용(per_schedule_monthly_usd). 넘으면 그 기간의 남은 실행을 건너뜀
- 전체 예약 합계: 하루 비용(total_daily_usd). 넘으면 그날 모든 예약을 멈춤. 예약 비용은 일일 예산(budget.daily_usd)에도 합산

비용은 실행 기록의 cost_usd(그 실행 세션의 모든 호출, 실패한 호출 포함, 공개 가격표 환산값)를 더한다. 하루·달의 경계는
예약별 상한은 예약의 시간대, 전체 상한은 schedule.default_timezone으로 센다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any

from ohbuba.schedule.spec import zone

FAILURE_STATUSES = frozenset({"error", "approval_stopped"})  # 연속 실패로 센다(승인 미처리 포함). 한도 중지는 세지 않는다
SUCCESS_STATUSES = frozenset({"completed"})
MONTH_DAYS = 30
_MAX_RUNS = 5000


def _num(value: Any, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return default
    return float(value)


def _when(rec: dict[str, Any]) -> datetime | None:
    for key in ("started_at", "slot"):
        text = rec.get(key)
        if isinstance(text, str):
            try:
                t = datetime.fromisoformat(text)
                return t if t.tzinfo else t.replace(tzinfo=UTC)
            except ValueError:
                continue
    return None


def run_cost(rec: dict[str, Any]) -> float:
    value = rec.get("cost_usd")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else 0.0


def day_start(now: datetime, tz_name: str) -> datetime:
    local = now.astimezone(zone(tz_name))
    return datetime.combine(local.date(), time(0), tzinfo=local.tzinfo)


def month_start(now: datetime, tz_name: str) -> datetime:
    local = now.astimezone(zone(tz_name))
    return datetime.combine(local.date().replace(day=1), time(0), tzinfo=local.tzinfo)


@dataclass(frozen=True)
class Block:
    code: str  # total_daily / schedule_daily / schedule_monthly
    text: str
    key: str  # 알림을 한 번만 남기기 위한 열쇠(기간 포함)


class Budget:
    def __init__(self, store: Any, cfg: dict[str, Any]) -> None:
        s = cfg.get("schedule", {}) if isinstance(cfg.get("schedule"), dict) else {}
        self.store = store
        self.per_daily = _num(s.get("per_schedule_daily_usd"), 2.0)
        self.per_monthly = _num(s.get("per_schedule_monthly_usd"), 20.0)
        self.total_daily = _num(s.get("total_daily_usd"), 5.0)
        limits = s.get("default_limits", {}) if isinstance(s.get("default_limits"), dict) else {}
        self.default_run = _num(limits.get("max_cost_usd"), 1.0)
        self.tz_name = str(s.get("default_timezone") or "Asia/Seoul")

    @staticmethod
    def _sum(records: list[dict[str, Any]], start: datetime) -> float:
        total = 0.0
        for rec in records:
            when = _when(rec)
            if when is not None and when >= start:
                total += run_cost(rec)
        return total

    def spent(self, sid: str, start: datetime) -> float:
        return self._sum(self.store.runs(sid, since=start), start)

    def total_today(self, now: datetime) -> float:
        start = day_start(now, self.tz_name)
        return self._sum(self.store.all_runs(since=start), start)

    def check(self, sched: Any, now: datetime) -> Block | None:
        """지금 이 예약을 시작하면 안 되는 상한이 있으면 그 이유."""
        total = self.total_today(now)
        today = day_start(now, self.tz_name).date().isoformat()
        if total >= self.total_daily:
            return Block("total_daily",
                         f"오늘 모든 예약의 비용 합계 ${total:.2f}가 전체 하루 상한 ${self.total_daily:.2f} 이상이라 오늘은 모든 예약을 멈춥니다",
                         f"total_daily:{today}")
        tz = sched.timezone
        day = self.spent(sched.id, day_start(now, tz))
        if day >= self.per_daily:
            return Block("schedule_daily",
                         f"이 예약의 오늘 비용 ${day:.2f}가 예약별 하루 상한 ${self.per_daily:.2f} 이상이라 오늘 남은 실행을 건너뜁니다",
                         f"schedule_daily:{sched.id}:{day_start(now, tz).date().isoformat()}")
        month = self.spent(sched.id, month_start(now, tz))
        if month >= self.per_monthly:
            return Block("schedule_monthly",
                         f"이 예약의 이번 달 비용 ${month:.2f}가 예약별 월 상한 ${self.per_monthly:.2f} 이상이라 이번 달 남은 실행을 건너뜁니다",
                         f"schedule_monthly:{sched.id}:{month_start(now, tz).date().isoformat()[:7]}")
        return None

    def allowance(self, sched: Any, now: datetime) -> tuple[float, str]:
        """이번 실행에 쓸 수 있는 비용과 그 값을 정한 상한. 세 겹 중 가장 작은 남은 금액이다."""
        tz = sched.timezone
        per_run = _num((sched.limits or {}).get("max_cost_usd"), self.default_run)
        options = [
            (per_run, "1회 비용 상한"),
            (self.per_daily - self.spent(sched.id, day_start(now, tz)), "예약별 하루 상한의 남은 금액"),
            (self.per_monthly - self.spent(sched.id, month_start(now, tz)), "예약별 월 상한의 남은 금액"),
            (self.total_daily - self.total_today(now), "전체 예약 하루 상한의 남은 금액"),
        ]
        amount, why = min(options, key=lambda o: o[0])
        return max(0.0, round(amount, 6)), why


    def ceiling(self, sched: Any, now: datetime) -> float:
        """한도 재검토가 1회 비용을 연장해도 넘지 못하는 값: 예약별 하루·월 상한과 전체 하루 상한의 남은 금액 중 가장 작은 것."""
        tz = sched.timezone
        left = min(self.per_daily - self.spent(sched.id, day_start(now, tz)),
                   self.per_monthly - self.spent(sched.id, month_start(now, tz)),
                   self.total_daily - self.total_today(now))
        return max(0.0, round(left, 6))


def consecutive_failures(records: list[dict[str, Any]]) -> int:
    """가장 최근부터 센 연속 실패 수. 완료가 나오거나 자동으로 꺼졌던 실행(사용자가 다시 켬)에 닿으면 멈춘다.

    놓침·건너뜀·일시 정지·중단됨은 실행하지 않았거나 공급자 사정이라 세지도 끊지도 않는다.
    한도 중지(시간·비용·단계 한도)도 세지도 끊지도 않는다(사용자 결정, Rev 2.13)."""
    n = 0
    for rec in sorted(records, key=lambda r: str(r.get("run_id", "")), reverse=True):
        if rec.get("auto_disabled"):
            break
        status = rec.get("status")
        if status in FAILURE_STATUSES:
            n += 1
        elif status in SUCCESS_STATUSES:
            break
    return n


def consecutive_limit_stops(records: list[dict[str, Any]]) -> int:
    """가장 최근부터 센 연속 한도 중지 수(표시용, 자동 동작 없음). 완료·오류·승인 필요 중지가 나오면 멈춘다."""
    n = 0
    for rec in sorted(records, key=lambda r: str(r.get("run_id", "")), reverse=True):
        if rec.get("auto_disabled"):
            break
        status = rec.get("status")
        if status == "limit_stopped":
            n += 1
        elif status in FAILURE_STATUSES or status in SUCCESS_STATUSES:
            break
    return n


def worst_month_usd(sched: Any, cfg: dict[str, Any], now: datetime) -> dict[str, Any]:
    """만들 때 카드에 보일 "최악의 경우 한 달 비용"(앞으로 30일).

    1회 상한 × 실행 횟수를 날마다 예약별 하루 상한으로 자르고, 합을 예약별 월 상한으로 자른 값."""
    b = Budget(None, cfg)
    per_run = _num((sched.limits or {}).get("max_cost_usd"), b.default_run)
    spec = sched.spec
    per_day: dict[str, int] = {}
    count = 0
    if spec is not None:
        end = now + timedelta(days=MONTH_DAYS)
        slot = spec.first_slot(now)
        while slot is not None and slot < end and count < _MAX_RUNS:
            key = slot.astimezone(zone(sched.timezone)).date().isoformat()
            per_day[key] = per_day.get(key, 0) + 1
            count += 1
            slot = spec.next_after(slot)
    raw = count * per_run
    daily_capped = sum(min(n * per_run, b.per_daily) for n in per_day.values())
    worst = min(daily_capped, b.per_monthly)
    return {"runs": count, "per_run_usd": per_run, "raw_usd": round(raw, 2), "worst_month_usd": round(worst, 2),
            "per_schedule_daily_usd": b.per_daily, "per_schedule_monthly_usd": b.per_monthly}
