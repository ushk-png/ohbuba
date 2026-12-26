"""하네스 묶음 1-1a의 코드 상수와 판정 함수. 모두 순수 계산이다(모델 호출, 입출력 없음). 상수는 사용하며 조정한다."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

SHORT_RUN_CALLS = 15  # 모델 호출이 이보다 적으면 짧은 작업(알림을 보내지 않고 기록)
RESEARCH_MIN_READS = 8  # 조사·분석형: 검색·읽기 최소 횟수(변경 0회일 때). 사용은 2차
NO_PROGRESS_TIME_RATIO = 0.5  # 시간 한도의 이 비율이 지났는데 새로 완료한 항목이 없으면 진척 부진
SAME_CALL_REPEATS = 3  # 같은 인자 + 같은 결과
STEP_WINDOW = 20  # 반복을 세는 최근 도구 호출 수(한도 재검토의 창과 같다)
REACTION_CALLS = 5  # 알림 뒤 반응을 보는 모델 호출 수
COMPACT_WINDOW = 5  # 압축 직전·직후를 비교하는 모델 호출 수
LONG_INPUT_TOKENS = 200_000
INPUT_BANDS = ((50_000, "<50k"), (100_000, "50k-100k"), (LONG_INPUT_TOKENS, "100k-200k"))
LONG_BAND = ">=200k"

# 알림 종류(설정 supervisor.meta.notice.<종류>)
SAME_CALL, SAME_ERROR, PLAN_STALL, NO_PROGRESS, COMPACTION, EVIDENCE = (
    "same_call", "same_error", "plan_stall", "no_progress", "compaction", "evidence")
KINDS = (SAME_CALL, SAME_ERROR, PLAN_STALL, NO_PROGRESS, COMPACTION, EVIDENCE)
TAG_NAMES = {SAME_ERROR: "같은 오류 반복", SAME_CALL: "같은 호출 반복", PLAN_STALL: "계획 항목 정체",
             NO_PROGRESS: "비용 대비 진척 부진"}
NO_TAG = "없음"

REACTED, IGNORED, UNKNOWN = "반응함", "무반응", "확인 불가"

# 조사형 판정에서 "변경"으로 세지 않는 내부 도구
NOT_A_CHANGE = frozenset({"plan_set", "ledger_record", "memory_save", "memory_update", "memory_forget",
                          "knowhow_draft_write"})


@dataclass(frozen=True)
class Step:
    """도구 호출 하나. call은 그 호출을 낸 모델 호출 번호(1부터)."""

    call: int
    tool: str
    args_key: str
    result_key: str
    ok: bool
    error_key: str | None = None
    blocked: bool = False  # 승인 거절·자동 규칙 등으로 실행하지 않음
    wrote: bool = False  # 파일을 실제로 바꿈
    test_run: bool = False  # 시험 명령을 실제로 실행함


def is_short_run(calls: int, minimum: int = SHORT_RUN_CALLS) -> bool:
    return calls < minimum


@dataclass(frozen=True)
class Tuning:
    """설정 `tuning.*`로 바꿀 수 있는 임계값(11-2, 감독관이 제안할 수 있는 허용 목록). 기본값은 위 상수."""

    same_call_repeats: int = SAME_CALL_REPEATS
    short_run_calls: int = SHORT_RUN_CALLS
    no_progress_time_ratio: float = NO_PROGRESS_TIME_RATIO


# 키 → (최소, 최대, 형식). 설정 스키마와 개선 제안 검증이 같은 표를 쓴다
TUNING_KEYS = {"tuning.same_call_repeats": (2, 10, int), "tuning.short_run_calls": (1, 100, int),
               "tuning.no_progress_time_ratio": (0.1, 1.0, float)}


def tuning_value_ok(key: str, value: Any) -> bool:
    if key not in TUNING_KEYS or isinstance(value, bool):
        return False
    low, high, kind = TUNING_KEYS[key]
    return isinstance(value, (int, float) if kind is float else int) and low <= value <= high


def tuning(raw: Any) -> Tuning:
    """설정 원본에서 읽는다. 없거나 범위를 벗어난 값은 기본값."""
    node = raw.get("tuning") if isinstance(raw, dict) else None
    node = node if isinstance(node, dict) else {}
    found = {key.split(".")[1]: node[key.split(".")[1]] for key in TUNING_KEYS
             if tuning_value_ok(key, node.get(key.split(".")[1]))}
    return Tuning(**found)


def classify_step(name: str, action_class: str, shell_read_only: bool = False) -> str | None:
    """조사형 판정용 분류: "change" / "read" / None(세지 않음). 셸은 기존 규칙이 읽기 전용이라 한 것만 읽기다."""
    if name in NOT_A_CHANGE:
        return None
    if name == "shell_run":
        return "read" if shell_read_only else "change"
    return "read" if action_class == "read" else "change"


def is_research_run(kinds: Iterable[str | None], searches: int = 0) -> bool:
    """변경 0회 그리고 검색·읽기(공급자 내장 검색 포함) 8회 이상."""
    seen = list(kinds)
    return "change" not in seen and seen.count("read") + searches >= RESEARCH_MIN_READS


def progress_stalled(elapsed_sec: float, limit_sec: float | None, items: int, done: int,
                     ratio: float = NO_PROGRESS_TIME_RATIO) -> bool:
    """목록(요구사항 또는 계획)이 있는 실행에서만: 시간 한도의 절반이 지났는데 완료된 항목이 0개."""
    if not limit_sec or limit_sec <= 0 or items <= 0:
        return False
    return elapsed_sec >= limit_sec * ratio and done <= 0


def _top(keys: Sequence[tuple]) -> tuple[tuple, int] | None:
    counts: dict[tuple, int] = {}
    for key in keys:
        counts[key] = counts.get(key, 0) + 1
    return max(counts.items(), key=lambda kv: kv[1], default=None)


def same_call(steps: Sequence[Step], repeats: int = SAME_CALL_REPEATS) -> tuple[str, int] | None:
    """최근 창에서 같은 인자 + 같은 결과가 3회 이상이면 (도구, 횟수). 결과가 다른 재실행은 세지 않는다."""
    window = steps[-STEP_WINDOW:]
    top = _top([(s.args_key, s.result_key) for s in window])
    if top is None or top[1] < repeats:
        return None
    name = next(s.tool for s in window if (s.args_key, s.result_key) == top[0])
    return name, top[1]


def same_error(steps: Sequence[Step], threshold: int) -> tuple[str, int] | None:
    """기존 한도 재검토 기준(최근 창의 같은 오류 threshold회 이상). (마지막으로 그 오류가 난 도구, 횟수)."""
    window = steps[-STEP_WINDOW:]
    errors = [s for s in window if not s.ok and s.error_key]
    top = _top([(s.error_key,) for s in errors])
    if top is None or top[1] < threshold:
        return None
    name = next(s.tool for s in reversed(errors) if s.error_key == top[0][0])
    return name, top[1]


def recurred(kind: str, steps: Sequence[Step], sent_call: int, error_threshold: int,
             repeats: int = SAME_CALL_REPEATS) -> bool:
    """알림을 본 호출(sent_call)부터 5호출 안에 같은 호출·같은 오류가 새로 생겼는가."""
    for index, step in enumerate(steps):
        if not sent_call <= step.call < sent_call + REACTION_CALLS:
            continue
        window = steps[max(0, index + 1 - STEP_WINDOW):index + 1]
        if kind == SAME_CALL:
            if sum((s.args_key, s.result_key) == (step.args_key, step.result_key) for s in window) >= repeats:
                return True
        elif not step.ok and step.error_key:
            if sum(not s.ok and s.error_key == step.error_key for s in window) >= error_threshold:
                return True
    return False


def reaction(calls: int, sent_call: int, signal_again: bool) -> str | None:
    """반복 신호(같은 호출·같은 오류)의 반응: 알림 뒤 5호출 안에 반복이 또 나면 바로 무반응, 안 나면 해소로 본다.
    아직 5호출이 지나지 않았으면 None(실행이 끝났으면 부르는 쪽이 확인 불가로 적는다)."""
    if signal_again:
        return IGNORED
    return REACTED if calls >= sent_call + REACTION_CALLS - 1 else None


def state_reaction(calls: int, sent_call: int, resolved: bool) -> str | None:
    """상태 신호(계획 항목 정체·진척 부진)의 반응: 조건이 해소되면 반응함, 5호출이 지나도 그대로면 무반응."""
    if resolved:
        return REACTED
    return IGNORED if calls >= sent_call + REACTION_CALLS - 1 else None


def compaction_reaction(steps: Sequence[Step], calls: int, sent_call: int, before: dict[str, int],
                        risen: Sequence[str]) -> str | None:
    """압축 품질 의심의 반응: 알림 뒤 5호출에서 늘었던 항목이 압축 전 수준 이하면 해소(반응함)."""
    if calls < sent_call + REACTION_CALLS - 1:
        return None
    now = window_counts([s for s in steps if sent_call <= s.call < sent_call + REACTION_CALLS])
    return REACTED if all(now[key] <= before[key] for key in risen) else IGNORED


def window_counts(steps: Sequence[Step]) -> dict[str, int]:
    """창 안의 (되풀이된 같은 호출 수, 되풀이된 같은 오류 수, 막힌 동작 수)."""
    calls = [(s.args_key, s.result_key) for s in steps]
    errors = [s.error_key for s in steps if not s.ok and s.error_key]
    return {SAME_CALL: len(calls) - len(set(calls)), SAME_ERROR: len(errors) - len(set(errors)),
            "blocked": sum(s.blocked for s in steps)}


def compare_compaction(steps: Sequence[Step], compact_call: int,
                       calls: int) -> tuple[dict[str, int], dict[str, int]] | None:
    """압축 직전 5호출과 직후 5호출의 수. 어느 쪽이든 5호출이 안 되면 None(비교하지 않음).

    compact_call: 압축 시점까지의 모델 호출 수. calls: 지금까지의 모델 호출 수."""
    if compact_call < COMPACT_WINDOW or calls < compact_call + COMPACT_WINDOW:
        return None
    before = [s for s in steps if compact_call - COMPACT_WINDOW < s.call <= compact_call]
    after = [s for s in steps if compact_call < s.call <= compact_call + COMPACT_WINDOW]
    return window_counts(before), window_counts(after)


def worse(before: dict[str, int], after: dict[str, int]) -> list[str]:
    """직후가 직전보다 늘어난 항목."""
    return [key for key in before if after.get(key, 0) > before[key]]


def failure_tags(seen: Iterable[str]) -> list[str]:
    found = set(seen)
    return [name for kind, name in TAG_NAMES.items() if kind in found] or [NO_TAG]


def tests_after_edit(steps: Sequence[Step]) -> int:
    """파일을 바꾼 뒤에 실행한 시험 명령 수."""
    edited, count = False, 0
    for step in steps:
        if step.test_run and edited:
            count += 1
        edited = edited or step.wrote
    return count


def input_band(tokens: int | None) -> str | None:
    """호출 하나의 입력 크기 구간. 공급자가 값을 주지 않았으면 None(알 수 없음)."""
    if tokens is None:
        return None
    return next((name for edge, name in INPUT_BANDS if tokens < edge), LONG_BAND)
