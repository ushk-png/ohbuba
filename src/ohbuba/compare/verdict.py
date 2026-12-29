"""전후 비교의 판정(작업 설계서 "판정과 작업 기록의 역할"). 모두 순수 계산이다. 숫자는 설계서의 임시값이다.

시도 하나는 True(통과), False(실패), None(비용 상한 등으로 못 돌림)이다. None은 실패로 세지 않고 따로 센다.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

TRIALS = 3
PASS_MIN = 2  # 세 번 중 두 번 이상이면 통과
RECHECK_MAX_PASS = 2  # 재확인까지 여섯 번 중 두 번 이하면 새 실패
GAIN_MIN_PASS = 4  # 재확인까지 여섯 번 중 네 번 이상이면 "늘었다"
OTHERS_NEEDED = 7  # 다른 방법의 문제. 채우지 못하면 "지켜보는 중"까지
STABLE_RUNS, STABLE_PASS = 9, 8  # 새 실패 판정에는 쌓인 기록 9번 중 8번 이상 통과한 문제만
OTHERS_WORSE, OTHERS_WATCH = 5, 3  # 다른 방법 7문제(21번)의 통과 횟수가 줄어든 수

NOTICE = "이 비교로는 좋아진 것을 거의 확인하기 어렵습니다. 참고용으로 보세요."  # 미리보기와 결과에 늘 보인다

KEEP, UNKNOWN, WORSE, WATCH, HELD = "유지", "차이 모름", "나빠짐", "지켜보는 중", "비교 보류"


def passed(trials: Sequence[bool | None]) -> bool | None:
    """문제 하나의 통과. 남은 시도가 결과를 바꿀 수 있으면 None(못 정함)."""
    if sum(t is True for t in trials) >= PASS_MIN:
        return True
    if sum(t is False for t in trials) >= TRIALS - PASS_MIN + 1:
        return False
    return None


def usable_before(before: Sequence[bool | None]) -> bool:
    """새 실패 판정과 다른 방법의 문제에 쓸 수 있는가: 바꾸기 전에 세 번 중 두 번 이상 통과."""
    return passed(before[:TRIALS]) is True


def suspect(before: Sequence[bool | None], after: Sequence[bool | None]) -> bool:
    """새로 실패하거나 새로 통과해 보이는가(바꾼 뒤의 판으로 3번 더 돌린다)."""
    was, now = passed(before[:TRIALS]), passed(after[:TRIALS])
    return was is not None and now is not None and was is not now


def new_failure(before: Sequence[bool | None], after: Sequence[bool | None]) -> bool:
    """재확인까지 본 새 실패: 바꾼 뒤 여섯 번 중 두 번 이하로 통과. 재확인을 다 못 돌렸으면 새 실패가 아니다."""
    judged = [t for t in after if t is not None]
    return usable_before(before) and suspect(before, after) and len(judged) >= TRIALS * 2 \
        and sum(judged) <= RECHECK_MAX_PASS


def new_pass(before: Sequence[bool | None], after: Sequence[bool | None]) -> bool:
    """재확인까지 본 새 통과: 바꾼 뒤 여섯 번 중 네 번 이상. 우연히 통과한 것은 세지 않는다."""
    judged = [t for t in after if t is not None]
    return passed(before[:TRIALS]) is False and suspect(before, after) and len(judged) >= TRIALS * 2 \
        and sum(judged) >= GAIN_MIN_PASS


def stable(history: Sequence[bool | None]) -> bool:
    """쌓인 기록(같은 설정 번호, 바꾸기 전)의 최근 9번 중 8번 이상 통과했는가."""
    recent = [t for t in history if t is not None][-STABLE_RUNS:]
    return len(recent) >= STABLE_RUNS and sum(recent) >= STABLE_PASS


@dataclass(frozen=True)
class Problem:
    before: Sequence[bool | None]
    after: Sequence[bool | None]  # 재확인한 문제는 뒤에 3번이 더 붙는다
    history: Sequence[bool | None] = ()  # 바꾸기 전 판의 쌓인 기록(이번 것 포함)


def _known(p: Problem) -> bool:
    return passed(p.before) is not None and passed(p.after[:TRIALS]) is not None


def cost_stops(trials: Sequence[Sequence[bool | None]]) -> int:
    return sum(t is None for one in trials for t in one)


def improved(problems: Sequence[Problem]) -> bool:
    """다른 방법의 문제를 돌릴 만큼 나아졌는가: 재확인까지 본 새 통과가 있고 새 실패가 없다."""
    return all(_known(p) for p in problems) and any(new_pass(p.before, p.after) for p in problems) \
        and not any(new_failure(p.before, p.after) for p in problems)


@dataclass(frozen=True)
class Verdict:
    result: str
    new_failed: tuple[int, ...] = ()  # 바꾼 방법 문제의 순번
    fixed: tuple[int, ...] = ()
    still_failing: tuple[int, ...] = ()
    cost_stopped: int = 0
    others_drop: int = 0


def judge(problems: Sequence[Problem], others: Sequence[Problem] = (), *, finished: bool = True) -> Verdict:
    """비교 하나의 판정. finished가 거짓(중지, 비용 상한)이면 판정하지 않는다.
    others의 바꾸기 전 결과는 고른 뒤에 새로 돈 것이다. 고르는 데 쓴 저장 결과는 합치지 않으므로, 새로 돈 결과로 다시 거르지 않는다."""
    everything = [*problems, *others]
    stops_before = cost_stops([p.before for p in everything])
    stops_after = cost_stops([p.after for p in everything])
    fixed = tuple(i for i, p in enumerate(problems) if new_pass(p.before, p.after))
    still = tuple(i for i, p in enumerate(problems)
                  if passed(p.before) is False and passed(p.after[:TRIALS]) is False)
    failed = tuple(i for i, p in enumerate(problems) if new_failure(p.before, p.after))
    drop = sum(sum(t is True for t in p.before[:TRIALS]) - sum(t is True for t in p.after[:TRIALS]) for p in others)
    facts = {"fixed": fixed, "still_failing": still, "cost_stopped": stops_before + stops_after, "others_drop": drop}
    if not finished or not problems or not all(_known(p) for p in everything):
        return Verdict(HELD, failed, **facts)
    counted = sum(1 for i in failed if stable(problems[i].history))  # 흔들리는 문제의 새 실패는 세지 않는다
    broke_elsewhere = sum(1 for p in others if new_failure(p.before, p.after) and stable(p.history))
    counted += broke_elsewhere
    if counted >= 2 or stops_after > stops_before or drop >= OTHERS_WORSE:
        return Verdict(WORSE, failed, **facts)
    if drop >= OTHERS_WATCH:
        return Verdict(WATCH, failed, **facts)
    if fixed and not failed and not broke_elsewhere:  # 완료율이 늘지 않으면 시간·비용이 좋아져도 "유지"가 아니다
        settled = all(stable(p.history) for p in everything if usable_before(p.before))
        if settled and len(others) >= OTHERS_NEEDED:
            return Verdict(KEEP, failed, **facts)
        return Verdict(WATCH, failed, **facts)  # 기록이나 다른 방법의 문제가 모자라면 "지켜보는 중"까지
    return Verdict(UNKNOWN, failed, **facts)
