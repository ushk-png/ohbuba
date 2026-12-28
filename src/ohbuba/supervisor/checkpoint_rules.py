"""하네스 묶음 1-2차의 코드 상수와 판정 함수: 결정 지점 점검(F)과 첫 답 검증(G). 모두 순수 계산이다."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence

from ohbuba.context import estimate_tokens
from ohbuba.supervisor import meta_rules

MIN_RUN_COST_USD = 0.30  # 실행의 누적 환산 비용이 이보다 적으면 발동하지 않는다
MAX_MODEL_USD = 0.15  # 감독 모델 호출(질문 이해 검토, 점검, 답 검증·완료 검토) 비용 합의 실행당 상한
COMPLETION_RESERVE_USD = 0.04  # 그중 답을 보낸 뒤의 검토(답 검증·완료 검토) 몫
MAX_CHECKPOINTS = 3
MAX_SCHEDULED_CHECKPOINTS = 1
LIMIT_NEAR_RATIO = 0.8
INPUT_MAX_TOKENS = 2000  # 점검·검증에 보내는 입력(지시문 제외)
ESTIMATE_OUTPUT_TOKENS = 2000  # 호출 전 비용 추정에 쓰는 출력(추론 포함) 크기
EFFORT = "low"
TIMEOUT_SEC = 60.0
MAX_FINDINGS = 3
MAX_REASON = 200

LIMIT = "limit"
STALL_KINDS = (meta_rules.SAME_CALL, meta_rules.SAME_ERROR, meta_rules.PLAN_STALL, meta_rules.NO_PROGRESS)
TRIGGER_NAMES = {meta_rules.SAME_CALL: "같은 호출 반복", meta_rules.SAME_ERROR: "같은 오류 반복",
                 meta_rules.PLAN_STALL: "계획 항목 정체", meta_rules.NO_PROGRESS: "진척 부진", LIMIT: "한도 80% 근처"}

CONTINUE = "계속"
# 고정 메뉴 → 일하는 쪽에 붙이는 고정 문장(계속은 붙이지 않는다)
MENU = {
    CONTINUE: "",
    "재계획": "남은 요구사항에 맞춰 계획을 다시 확인하세요.",
    "다른 길 있을 듯": "같은 방식을 되풀이하지 말고 다른 방법을 검토하세요.",
    "사용자에게 질문": "꼭 필요한 정보가 없어 진행할 수 없다면 사용자에게 물어보세요.",
    "중단 제안": "더 해도 진척이 어렵다면 지금까지 한 일과 못 한 일을 정리해 답하는 것을 검토하세요.",
}
FINDING_KINDS = ("반대 근거", "빠진 것", "근거 부족")
NO_FINDING = "없음"


def eligible(run_cost_usd: float, calls: int, short_run_calls: int = meta_rules.SHORT_RUN_CALLS) -> bool:
    return run_cost_usd >= MIN_RUN_COST_USD and not meta_rules.is_short_run(calls, short_run_calls)


def limit_near(usage: Mapping[str, tuple[float, float | None]]) -> bool:
    """usage: 한도 종류 → (쓴 양, 한도). 어느 하나라도 80%에 닿았는가."""
    return any(cap is not None and cap > 0 and used >= cap * LIMIT_NEAR_RATIO for used, cap in usage.values())


def next_trigger(signals: Collection[str], near: bool, fired: Collection[str], count: int,
                 scheduled: bool) -> str | None:
    """이번에 점검을 부를 이유. 종류마다 실행당 한 번이고, 계획 항목 완료는 이유가 아니다."""
    if count >= (MAX_SCHEDULED_CHECKPOINTS if scheduled else MAX_CHECKPOINTS):
        return None
    for kind in STALL_KINDS:
        if kind in signals and kind not in fired:
            return kind
    return LIMIT if near and LIMIT not in fired else None


def within_cap(spent_usd: float, estimate_usd: float, keep_usd: float = 0.0) -> bool:
    """keep_usd는 뒤의 검토를 위해 남겨 둘 금액."""
    return spent_usd + estimate_usd <= MAX_MODEL_USD - keep_usd + 1e-9


def clip(text: str, max_tokens: int) -> str:
    while text and estimate_tokens(text) > max_tokens:
        text = text[:int(len(text) * 0.9)]
    return text


def build_input(sections: Sequence[tuple[str, str, int]]) -> str:
    """(제목, 본문, 토큰 상한) 순서대로 잇는다. 전체도 INPUT_MAX_TOKENS 안이다. 뒤에 있는 것부터 잘린다."""
    body = "\n\n".join(f"## {title}\n{clip(text, cap) or '(없음)'}" for title, text, cap in sections)
    return clip(body, INPUT_MAX_TOKENS)


def _line(text: str) -> str:
    return text.strip().strip("*`\"'[].- ").strip()


def parse_menu(answer: str) -> tuple[str, str] | None:
    """첫 줄이 고정 메뉴 이름과 정확히 같을 때만 (이름, 이유). 아니면 None."""
    lines = [line for line in (answer or "").splitlines() if line.strip()]
    if not lines:
        return None
    menu = _line(re.sub(r"^\s*판정\s*:", "", lines[0]))
    if menu not in MENU:
        return None
    return menu, " ".join(line.strip() for line in lines[1:])[:MAX_REASON]


def parse_findings(answer: str, numbers: Collection[int]) -> list[tuple[str, int, str]] | None:
    """`종류 | 요구사항 번호 | 설명` 줄. "없음"이면 빈 목록, 형식에 맞는 줄이 하나도 없으면 None.
    목록에 없는 번호는 0(해당 요구사항 없음)으로 바꾼다."""
    out: list[tuple[str, int, str]] = []
    for line in (answer or "").splitlines():
        if not out and _line(line) == NO_FINDING:
            return []
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 2 or _line(parts[0]) not in FINDING_KINDS:
            continue
        digits = re.search(r"\d+", parts[1])
        number = int(digits.group()) if digits else 0
        out.append((_line(parts[0]), number if number in numbers else 0, " ".join(parts[2:])[:MAX_REASON]))
    return out[:MAX_FINDINGS] or None


def finding_names(findings: Sequence[tuple[str, int, str]]) -> str:
    """일하는 쪽에 주는 것: 종류 이름과 요구사항 번호뿐(모델이 쓴 글은 넣지 않는다)."""
    names = [f"{kind}(요구사항 {n}번)" if n else kind for kind, n, _ in findings]
    return ", ".join(dict.fromkeys(names))
