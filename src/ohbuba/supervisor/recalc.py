"""감독관 개선 11-4: 임계값을 바꾸면 지난 알림이 어떻게 됐을지, 기록된 숫자만으로 다시 센다. 모델 호출이 없다.

확인할 수 있는 것은 좁다(화면과 보고에 그대로 적는다).
- [실제 문제였음] 사례: 새 값에서도 떴을지, 사라졌을지. 사례 파일에는 실제 문제만 있다.
- [무관함]을 누른 알림: 그때 저장한 숫자가 있어, 새 값에서 사라졌을지. 누르지 않은 알림은 오탐인지 모른다.
- 값을 낮출 때 새로 떴을 알림은 기록이 없어 알 수 없다.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ohbuba.supervisor import meta_rules

# 설정 키 → (영향을 받는 알림 종류, 알림 때 떠 둔 숫자, 그 숫자가 새 값에서도 알림이 되는가)
_RULES = {
    "tuning.same_call_repeats": ((meta_rules.SAME_CALL,), "repeats", lambda n, new: n >= new),
    # 알림은 다음 호출에 붙으므로 그때의 호출 수 + 1을 견준다. 근거 불일치 카드는 짧은 작업에도 뜬다
    "tuning.short_run_calls": (tuple(k for k in meta_rules.KINDS if k != meta_rules.EVIDENCE), "model_calls",
                               lambda n, new: not meta_rules.is_short_run(n + 1, new)),
    "tuning.no_progress_time_ratio": ((meta_rules.NO_PROGRESS,), "time_ratio", lambda n, new: n >= new),
}


def recalculate(key: str, value: float, real: Sequence[tuple[str, dict[str, Any]]],
                irrelevant: Sequence[tuple[str, dict[str, Any]]]) -> dict[str, int]:
    """real·irrelevant: (알림 종류, 판정 입력 숫자). 돌려주는 값은 건수뿐이다."""
    kinds, field, fires = _RULES[key]
    out = {"real_kept": 0, "real_lost": 0, "noise_kept": 0, "noise_removed": 0, "unknown": 0}
    for rows, kept, lost in ((real, "real_kept", "real_lost"), (irrelevant, "noise_kept", "noise_removed")):
        for kind, numbers in rows:
            if kind not in kinds:
                continue
            seen = numbers.get(field)
            out["unknown" if seen is None else kept if fires(seen, value) else lost] += 1
    return out


def summary(result: dict[str, int], old: float, value: float) -> str:
    """개선 카드에 붙이는 한 줄. 확인하지 못한 것을 함께 적는다."""
    real, noise = result["real_kept"] + result["real_lost"], result["noise_kept"] + result["noise_removed"]
    if not real and not noise:
        line = "기록된 알림이 없어 이 값의 효과는 확인할 수 없어요."
    else:
        line = (f"실제 문제 {real}건 중 {result['real_lost']}건이 사라지고, "
                f"무관함 표시 {noise}건 중 {result['noise_removed']}건이 사라져요.")
    if value < old:
        line += " 값을 낮추면 새로 뜰 알림은 알 수 없어요."
    elif not noise:
        line += " 무관함 표시가 없어 오탐이 줄어드는지는 확인할 수 없어요."
    return line
