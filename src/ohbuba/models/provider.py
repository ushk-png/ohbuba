"""모델 공급자 인터페이스와 능력 선언. Grok(xAI)과 Claude(구독, `claude` CLI)를 등록한다.

공급자는 이름으로 등록하고, 라우터와 설정 화면은 선언만 보고 판단한다. 세션 도중 공급자·모델 전환은 막는다
(프롬프트 캐시가 깨지기 때문이며, 전환은 새 세션으로 한다).
"""

from __future__ import annotations

from dataclasses import dataclass

from ohbuba.gateway.registry import Registry, SecurityDecl


@dataclass(frozen=True)
class ModelSpec:
    name: str
    tier: str  # small / medium / large
    context_tokens: int | None  # 컨텍스트 한도(확인되지 않았으면 None)
    reasoning: tuple[str, ...] = ()  # 이 모델이 실제로 지원하는 추론 강도(공급자 값). 확인하지 못했으면 비워 둔다
    reasoning_note: str = ""  # 비어 있을 때 화면에 보여 줄 이유


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    kind: str  # llm
    auth: str  # oauth / api_key
    models: tuple[ModelSpec, ...]
    price_table: str  # 가격표(구간별 단가, 검색 단가)가 있는 곳(설정 경로나 코드). 공급자별로 두고 하루 상한은 합계에 적용
    cache: str  # 캐시 방식(키, 유지 시간)
    builtin_search: bool
    input_kinds: tuple[str, ...]  # text / image / audio
    data_destination: str  # 내용이 나가는 곳(운영 주체와 보관·학습 정책을 확인할 곳)
    error_classes: dict[str, str]  # 오류 → transient(일시적) / permanent(영구)


GROK = ProviderSpec(
    name="xai", kind="llm", auth="oauth",
    # 구독 로그인 경로에서 low와 high를 실측했다(reports/harness-reasoning-check). medium과 xhigh는 공급자 문서 근거. "none"은 넣지 않는다
    models=(ModelSpec("grok-4.7", "large", None, ("low", "medium", "high", "xhigh")),),
    price_table="budget.prices_usd_per_mtok",
    cache="요청 머리글 x-grok-conv-id(세션마다 하나로 고정). 유지 시간은 공급자 정책",
    builtin_search=True,
    input_kinds=("text", "image"),  # grok-4.7은 이미지 입력을 받는다(공급자 문서 확인, 2F-17)
    data_destination="xAI(대화와 파일이 xAI 서버로 전송됨). 보관·학습 정책은 xAI의 약관과 개인정보 처리방침에서 확인",
    error_classes={"401": "permanent", "400": "permanent", "403": "permanent", "429": "transient", "5xx": "transient"},
)

# Claude 구독의 환산용(USD / 100만 토큰). platform.claude.com/docs/en/about-claude/pricing의 Sonnet 5.5, 2026-12-29 확인.
# 입력 단가는 `claude -p`가 쓰는 1시간 캐시 쓰기 값이다(새 입력이 거의 모두 캐시 쓰기). 청구액이 아닌 환산값.
_CLAUDE_TIER = {"input": 4.00, "cached_input": 0.10, "output": 10.00}
CLAUDE_PRICES = {"default": _CLAUDE_TIER, "long_context": {"threshold_tokens": 200_000, **_CLAUDE_TIER}}

CLAUDE = ProviderSpec(
    name="claude-cli", kind="llm", auth="oauth",
    # 구독 로그인 경로에서 실호출로 확인한 모델과 강도만 올린다(reports/claude-provider)
    models=(ModelSpec("sonnet", "medium", None, ("low",)),),
    price_table="models.provider.CLAUDE_PRICES",
    cache="`claude` CLI가 정한다",
    builtin_search=False,
    input_kinds=("text",),
    data_destination="Anthropic(대화와 파일이 Anthropic 서버로 전송됨). 보관·학습 정책은 Anthropic의 약관과 개인정보 처리방침에서 확인",
    error_classes={"401": "permanent", "400": "permanent", "403": "permanent", "429": "transient", "5xx": "transient"},
)

REASONING_LABELS = {"minimal": "아주 낮음", "low": "낮음", "medium": "보통", "high": "높음", "xhigh": "아주 높음"}  # 화면 이름. 내부 값은 공급자 이름


def provider_of(model: str | None, default: str = "xai") -> str:
    """모델 이름을 선언한 공급자. 어느 선언에도 없으면 default."""
    for entry in PROVIDERS.entries():
        if any(m.name == model for m in entry.obj.models):
            return entry.name
    return default


def model_catalog(provider: str) -> list[ModelSpec]:
    """설정된 공급자에서 고를 수 있는 모델(코드의 공급자 선언이 유일한 원천)."""
    entry = PROVIDERS.get(provider)
    return list(entry.obj.models) if entry is not None else []


def check_model_choice(provider: str, model: str, effort: str) -> str | None:
    """고른 모델과 추론 강도가 선언에 있는지 본다. 문제가 있으면 이유, 없으면 None. effort가 빈 값이면 공급자 기본."""
    spec = next((m for m in model_catalog(provider) if m.name == model), None)
    if spec is None:
        return "이 공급자에서 쓸 수 있는 모델이 아닙니다"
    if effort and effort not in spec.reasoning:
        return "이 모델이 지원하는 추론 강도가 아닙니다"
    return None


def effective_effort(provider: str, model: str, chosen: str, *, start: str) -> str:
    """모델 호출에 실어 보낼 추론 강도. 고른 값이 없으면 start. 선택이 닫혀 있거나 선언에 없는 값이면 빈 값(보내지 않음).
    빈 값은 공급자 기본(grok-4.7은 high)이다."""
    value = chosen or start
    return value if check_model_choice(provider, model, value) is None else ""


PROVIDERS = Registry("provider")
PROVIDERS.register("xai", GROK, security=SecurityDecl(trust="medium", risk="medium", remote_changeable=False))
PROVIDERS.register("claude-cli", CLAUDE, security=SecurityDecl(trust="medium", risk="medium", remote_changeable=False))
