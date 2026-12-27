"""잦은 승인 카드 줄이기 제안(설계서 5단계 다).

- 기존 승인 기록(ApprovalLog)과 기존 카드 학습 규칙(safety/rules.py)을 먼저 본다.
- 거의 늘 그대로 허용한 읽기·중위험 카드 종류만 찾아 제안한다.
- 고위험·외부 전송·예약·보호 항목 등 규칙으로 자동 허용할 수 없는 종류는 제안하지 않는다.
- 규칙은 사용자만 바꾼다: 이 모듈은 읽기·제안만 하고 RulesStore를 절대 수정하지 않는다.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ohbuba.safety import rules as rules_mod

_ELIGIBLE_TIERS = frozenset({"read", "medium", "읽기", "중위험", "되돌릴 수 있음"})
_FORBIDDEN_TOOLS = frozenset({"git_push", "files_delete", "schedule_create", "telegram_send_file"})


@dataclass(frozen=True)
class CardReduceSuggestion:
    tool: str
    target: str
    tier: str
    approved_count: int
    denied_count: int
    message: str


def _already_covered(tool: str, target: str, existing_rules: Iterable[Any]) -> bool:
    for r in existing_rules:
        r_tool = getattr(r, "tool", None) if not isinstance(r, Mapping) else r.get("tool")
        r_kind = getattr(r, "kind", None) if not isinstance(r, Mapping) else r.get("kind")
        r_match = getattr(r, "match", None) if not isinstance(r, Mapping) else r.get("match")
        if r_tool != tool:
            continue
        if r_kind in ("tool", "folder_edit"):
            return True
        if r_kind == "shell" and r_match and str(r_match).strip() == target.strip():
            return True
    return False


def find_frequent_card_candidates(
    rows: Iterable[Mapping[str, Any]],
    existing_rules: Iterable[Any] = (),
    *,
    min_approvals: int = 5,
    min_approve_ratio: float = 0.9,
) -> list[CardReduceSuggestion]:
    """승인 기록에서 거의 늘 그대로 허용된 카드 종류를 찾아 줄이기 제안을 만든다.

    기존 규칙(existing_rules)이 이미 다루는 종류나 고위험·불투명 셸 명령은 제외한다.
    """
    rules_list = list(existing_rules)
    counts: dict[tuple[str, str, str], list[int]] = defaultdict(lambda: [0, 0])
    for row in rows:
        tool = str(row.get("tool") or "").strip()
        target = str(row.get("target") or "").strip()
        tier = str(row.get("tier") or "").strip().lower()
        result = str(row.get("result") or "").strip()
        if not tool or tool in _FORBIDDEN_TOOLS:
            continue
        if tier not in _ELIGIBLE_TIERS:
            continue
        if tool == "shell_run" and (not target or rules_mod._OPAQUE.search(target)):
            continue
        key = (tool, target, tier)
        if result == "허용":
            counts[key][0] += 1
        elif result in ("거절", "거부"):
            counts[key][1] += 1

    suggestions: list[CardReduceSuggestion] = []
    for (tool, target, tier), (ok, denied) in sorted(counts.items(), key=lambda kv: (-kv[1][0], kv[0])):
        total = ok + denied
        if ok < min_approvals or total == 0:
            continue
        if (ok / total) < min_approve_ratio:
            continue
        if _already_covered(tool, target, rules_list):
            continue
        label = f"{tool} (`{target}`)" if target else tool
        suggestions.append(
            CardReduceSuggestion(
                tool=tool,
                target=target,
                tier=tier,
                approved_count=ok,
                denied_count=denied,
                message=(
                    f"잦은 카드 줄이기 제안: {label} 카드를 최근 {total}번 중 {ok}번 그대로 허용했습니다. "
                    "다음에 같은 카드가 뜨면 카드의 [이번 대화 허용]이나 [이 폴더 허용] 단추로 다시 묻지 않게 할 수 있습니다(규칙은 사용자만 만듭니다)."
                ),
            )
        )
    return suggestions
