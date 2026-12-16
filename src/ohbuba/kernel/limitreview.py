"""한도 재검토와 유예 수준(Rev 2.3 파트 A). 한도에 닿았을 때 "거의 끝난 것"과 "루프"를 가르고, 연장 여부는 코드가 정한다.

- 연장 가능한(soft) 한도: 1회 실행 시간, 1회 비용·단계 수(예약 실행에만 있음). 하루 예산, 승인 횟수·대기, 공급자 오류 재시도,
  작업 메모리 크기, 상위 시간 한도(limits.hard_max_minutes)는 어떤 경우에도 풀지 않는다.
- 모델은 연장을 "요청"하고 근거를 낼 뿐이다. 근거는 코드가 기록에서 확인하고, 양은 유예 수준 규칙이 정한다.
- 이 파일은 순수한 계산(사실 모으기, 응답 해석, 근거 확인, 결정)만 한다. 모델 호출과 카드는 kernel이 부른다.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

KINDS = ("time", "cost", "steps")
KIND_NAMES = {"time": "시간", "cost": "비용", "steps": "단계 수"}
VERDICTS = ("extend", "stop", "ask_user")
HISTORY_WINDOW = 20
EVIDENCE_MAX = 3

REVIEW_INSTRUCTION = (
    "[한도 재검토] 한도에 닿아 작업을 잠시 멈췄습니다. 아래 사실은 코드가 기록에서 직접 센 값입니다. "
    "연장이 필요한 이유를 사실로 대세요. 반복하거나 막혀 있으면 stop 하세요. 확신이 없으면 ask_user를 택하세요. "
    "도구를 부르지 말고, 다른 말 없이 아래 형식의 JSON 하나만 답하세요.\n"
    '{"verdict": "extend|stop|ask_user", "remaining_work": "남은 일 한 문장", "remaining_steps_estimate": 숫자, '
    '"extra_minutes": 숫자, "extra_cost_usd": 숫자, "evidence": ["완료된 일을 가리키는 사실 1~3개(파일명, 시험 결과 등)"]}'
)


# ---------------------------------------------------------------- 유예 수준
@dataclass(frozen=True)
class Level:
    max_extensions: int
    time_x: float
    cost_x: float
    steps_x: float


@dataclass(frozen=True)
class Grace:
    """설정(limits.*)에서 읽은 유예 정책. level 0은 끔(재검토 없이 기존처럼 중단)."""

    level: int
    rule: Level
    hard_max_sec: float
    review_max_usd: float
    repeat_calls: int
    repeat_errors: int
    no_progress_steps: int

    @property
    def enabled(self) -> bool:
        return self.level > 0

    def multiplier(self, kind: str) -> float:
        return {"time": self.rule.time_x, "cost": self.rule.cost_x, "steps": self.rule.steps_x}[kind]


def grace_from_config(raw: dict[str, Any], *, scheduled: bool, override: int | None = None) -> Grace:
    limits = raw.get("limits") if isinstance(raw.get("limits"), dict) else {}
    grace = limits.get("grace") if isinstance(limits.get("grace"), dict) else {}
    key = "level_scheduled" if scheduled else "level_interactive"
    ok = isinstance(override, int) and not isinstance(override, bool) and 0 <= override <= 3
    level = override if ok else int(grace.get(key, 1))
    levels = grace.get("levels") if isinstance(grace.get("levels"), dict) else {}
    block: dict[str, Any] = {}  # 설정 파일에 손으로 쓴 숫자 키(1:)와 화면이 쓰는 문자 키("1")를 모두 받는다
    for key in (str(level), level):
        if isinstance(levels.get(key), dict):
            block.update(levels[key])
    if level > 0:
        rule = Level(int(block.get("max_extensions", 0)), float(block.get("time_x", 1.0)),
                     float(block.get("cost_x", 1.0)), float(block.get("steps_x", 1.0)))
    else:
        rule = Level(0, 1.0, 1.0, 1.0)
    return Grace(
        level=level, rule=rule,
        hard_max_sec=float(limits.get("hard_max_minutes", 25)) * 60,
        review_max_usd=float(limits.get("review_call_max_usd", 0.05)),
        repeat_calls=int(grace.get("loop_repeat_calls", 3)), repeat_errors=int(grace.get("loop_repeat_errors", 3)),
        no_progress_steps=int(grace.get("loop_no_progress_steps", 10)),
    )


# ---------------------------------------------------------------- 사실 모으기(W2)
@dataclass
class Step:
    """실행 기록 한 줄: 도구 호출 하나. 코드가 도구 결과에서 직접 채운다."""

    name: str
    args_key: str
    ok: bool
    error_key: str | None = None
    progress: str | None = None  # file_changed / tests_passed / new_info / plan_done 중 하나(없으면 None)
    detail: str = ""  # 변경한 경로, 읽은 곳, 시험 결과 같은 짧은 사실


@dataclass
class Facts:
    repeated_call: tuple[str, int] | None
    repeated_error: tuple[str, int] | None
    progress_in_window: bool
    progress_signals: tuple[str, ...]
    changed_files: tuple[str, ...]
    test_results: tuple[str, ...]
    done_items: tuple[str, ...]
    read_sources: tuple[str, ...]
    plan_done: int | None
    plan_total: int | None
    used: dict[str, float]
    limits: dict[str, float]

    @property
    def loop_suspect(self) -> bool:
        return self.repeated_call is not None or self.repeated_error is not None or not self.progress_in_window

    def loop_reason(self, grace: Grace) -> str:
        if self.repeated_call is not None:
            return f"반복 중이라 멈췄습니다(같은 {self.repeated_call[0]} 호출 {self.repeated_call[1]}회)"
        if self.repeated_error is not None:
            return f"반복 중이라 멈췄습니다(같은 오류 {self.repeated_error[1]}회)"
        return f"진전이 없어 멈췄습니다(최근 {grace.no_progress_steps}단계 동안 새 파일·시험·계획·정보가 없음)"

    def for_model(self) -> dict[str, Any]:
        return {
            "limits": self.limits, "used": self.used, "changed_files": list(self.changed_files[:20]),
            "test_results": list(self.test_results[-5:]), "completed_plan_items": list(self.done_items[-10:]),
            "plan": None if self.plan_total is None else f"{self.plan_done}/{self.plan_total}",
            "progress_signals_recent": list(self.progress_signals), "read_sources": list(self.read_sources[:10]),
        }


def args_key(name: str, raw_args: str) -> str:
    return f"{name}:{hashlib.sha256(raw_args.encode('utf-8')).hexdigest()[:16]}"


def error_key(text: str) -> str:
    first = next((line for line in text.splitlines() if line.strip()), "")
    return hashlib.sha256(first.strip().encode("utf-8")).hexdigest()[:16]


def result_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


_PASSED = re.compile(r"(\d+)\s+passed")


def passed_count(text: str) -> int | None:
    found = [int(n) for n in _PASSED.findall(text)]
    return found[-1] if found else None


def collect(history: list[Step], grace: Grace, *, used: dict[str, float], limits: dict[str, float],
            plan: tuple[int, int, tuple[str, ...]] | None) -> Facts:
    window = history[-HISTORY_WINDOW:]
    calls: dict[str, int] = {}
    names: dict[str, str] = {}
    for st in window:
        calls[st.args_key] = calls.get(st.args_key, 0) + 1
        names[st.args_key] = st.name
    rep_call = max(calls.items(), key=lambda kv: kv[1], default=None)
    repeated_call = (names[rep_call[0]], rep_call[1]) if rep_call and rep_call[1] >= grace.repeat_calls else None
    errs: dict[str, int] = {}
    for st in window:
        if not st.ok and st.error_key:
            errs[st.error_key] = errs.get(st.error_key, 0) + 1
    rep_err = max(errs.items(), key=lambda kv: kv[1], default=None)
    repeated_error = rep_err if rep_err and rep_err[1] >= grace.repeat_errors else None
    recent = history[-grace.no_progress_steps:]
    signals = tuple(dict.fromkeys(st.progress for st in recent if st.progress))
    changed = tuple(dict.fromkeys(st.detail for st in history if st.progress == "file_changed" and st.detail))
    tests = tuple(st.detail for st in history if st.progress == "tests_passed" and st.detail)
    reads = tuple(dict.fromkeys(st.detail for st in history if st.progress == "new_info" and st.detail))
    return Facts(
        repeated_call=repeated_call, repeated_error=repeated_error, progress_in_window=bool(signals),
        progress_signals=signals, changed_files=changed, test_results=tests,
        done_items=plan[2] if plan else (), read_sources=reads, plan_done=plan[0] if plan else None,
        plan_total=plan[1] if plan else None, used=used, limits=limits,
    )


# ---------------------------------------------------------------- 재검토 응답 해석(W3)
@dataclass(frozen=True)
class Review:
    verdict: str
    remaining_work: str
    steps: int
    minutes: float
    cost: float
    evidence: tuple[str, ...]


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value < 0 or value > 1e6:
        return None
    return float(value)


def parse_review(text: str | None) -> tuple[Review | None, str]:
    """모델 출력 → (Review, "") 또는 (None, 이유). 형식을 어기면 연장하지 않는다."""
    body = (text or "").strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", body, re.S)
    if fence:
        body = fence.group(1)
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return None, "재검토 답이 JSON 형식이 아님"
    if not isinstance(data, dict):
        return None, "재검토 답이 객체가 아님"
    verdict = data.get("verdict")
    if verdict not in VERDICTS:
        return None, "verdict가 extend, stop, ask_user 중 하나가 아님"
    work = data.get("remaining_work")
    steps, minutes, cost = (_num(data.get("remaining_steps_estimate")), _num(data.get("extra_minutes")),
                            _num(data.get("extra_cost_usd")))
    evidence = data.get("evidence")
    if not isinstance(work, str) or steps is None or minutes is None or cost is None:
        return None, "필수 항목이 없거나 숫자가 아님"
    good = (isinstance(evidence, list) and 0 < len(evidence) <= EVIDENCE_MAX
            and all(isinstance(e, str) and e.strip() for e in evidence))
    if not good:
        return None, "evidence가 1~3개의 문장이 아님"
    return Review(verdict, work.strip()[:200], int(steps), minutes, cost,
                  tuple(e.strip()[:200] for e in evidence)), ""


def evidence_ok(review: Review, facts: Facts) -> bool:
    """모델이 댄 근거가 코드가 모은 사실과 맞는가: 실제로 변경한 파일, 통과한 시험, 완료한 계획 항목을 가리켜야 한다.
    변경한 것이 하나도 없는 읽기 중심 작업이면 읽은 곳도 근거가 된다."""
    pool = [*facts.changed_files, *facts.test_results, *facts.done_items]
    if not facts.changed_files and not facts.test_results:
        pool += list(facts.read_sources)
    pool = [p.lower() for p in pool if p]
    for item in review.evidence:
        low = item.lower()
        for fact in pool:
            base = fact.rsplit("/", 1)[-1]
            if fact in low or (len(base) >= 3 and base in low):
                return True
    return False


# ---------------------------------------------------------------- 연장 결정(W4)
@dataclass
class Granted:
    """이번 실행에서 연장해 준 합계(기본 한도 위에 더해진다)."""

    extensions: int = 0
    time_sec: float = 0.0
    cost_usd: float = 0.0
    steps: int = 0

    def amount(self, kind: str) -> float:
        return {"time": self.time_sec, "cost": self.cost_usd, "steps": float(self.steps)}[kind]

    def add(self, kind: str, amount: float) -> None:
        if kind == "time":
            self.time_sec += amount
        elif kind == "cost":
            self.cost_usd += amount
        else:
            self.steps += int(amount)


def hard_total(kind: str, grace: Grace, ceiling: float | None, base: float) -> float:
    """어떤 경우에도 넘지 못하는 총 한도: 시간은 상위 시간 한도, 비용은 예약별·전체 상한의 남은 금액, 단계 수는 없음."""
    if kind == "time":
        return grace.hard_max_sec
    if kind == "cost":
        return ceiling if ceiling is not None else base
    return float("inf")


def requested(kind: str, review: Review) -> float:
    return {"time": review.minutes * 60, "cost": review.cost, "steps": float(review.steps)}[kind]


def hard_room(kind: str, grace: Grace, base: float, granted: Granted, ceiling: float | None) -> float:
    """수준 배수와 상관없이 hard 한도까지 남은 양(사용자가 카드로 허락하거나 /계속으로 이어 갈 때의 한계)."""
    return max(0.0, hard_total(kind, grace, ceiling, base) - base - granted.amount(kind))


@dataclass(frozen=True)
class Decision:
    action: str  # extend | ask | stop
    amount: float = 0.0
    reason: str = ""


def decide(kind: str, review: Review, grace: Grace, base: float, granted: Granted, *, used: float,
           ceiling: float | None, spent_today: float | None, daily_usd: float) -> Decision:
    """연장 결정. verdict와 근거 확인은 부르는 쪽이 먼저 거른다. 여기서는 수준 규칙과 hard 한도만 본다.

    새 한도는 "지금까지 쓴 양 + 모델이 요청한 양"이며, 수준의 배수(기본 한도 대비 총 상한)와 hard 한도를 넘지 못한다."""
    want = requested(kind, review)
    if want <= 0:
        return Decision("stop", reason="재검토 답에 연장할 양이 없음")
    if spent_today is not None and spent_today + review.cost >= daily_usd:
        return Decision("stop", reason="하루 예산에 가까워 연장하지 않았습니다")
    current = base + granted.amount(kind)
    hard = hard_total(kind, grace, ceiling, base)
    if current >= hard:
        why = (f"상위 시간 한도({grace.hard_max_sec / 60:g}분)에 닿아 더 연장할 수 없습니다" if kind == "time"
               else "예약별·전체 비용 상한에 닿아 더 연장할 수 없습니다")
        return Decision("stop", reason=why)
    target = used + want
    soft = base * grace.multiplier(kind)
    if granted.extensions >= grace.rule.max_extensions or current >= soft or soft <= used:
        why = ("연장 횟수를 모두 사용했습니다" if granted.extensions >= grace.rule.max_extensions
               else "배수 상한에 닿았습니다")
        return Decision("ask", amount=max(0.0, min(target, hard) - current), reason=why)
    return Decision("extend", amount=max(0.0, min(target, soft, hard) - current))
