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
    failure_effort: str = ""  # 실행 중 실패하면 올릴 강도(사용자가 고르는 값이 아니다). 빈 값이면 하지 않는다


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    kind: str  # llm
    auth: str  # oauth / api_key
    models: tuple[ModelSpec, ...]
    price_table: str  # 가격표(구간별 단가, 검색 단가)가 있는 곳(설정 경로나 코드). 공급자별로 두고 하루 상한은 합계에 적용
    cache: str  # 캐시 방식(키, 유지 시간)
    builtin_search: bool  # 공급자가 실행하는 내장 웹 검색. 요청의 web_search와 지시문(검색 안내)이 이 선언을 따른다
    input_kinds: tuple[str, ...]  # text / image / audio. 첨부 이미지를 모델에 보낼지는 이 선언을 따른다
    data_destination: str  # 내용이 나가는 곳(운영 주체와 보관·학습 정책을 확인할 곳)
    error_classes: dict[str, str]  # 오류 → transient(일시적) / permanent(영구)
    model_aids: bool = True  # 모델 성능 보강(이해 기록, 반복·정체 알림, 재촉)을 모델에게 붙이는가. 승인·금지·차단·검사는 이 값과 무관하다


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

# Claude 구독의 환산용(USD / 100만 토큰). platform.claude.com/docs/en/about-claude/pricing 의 모델별 값, 2026-12-29 확인.
# 입력 단가는 `claude -p`가 쓰는 1시간 캐시 쓰기 값이다(새 입력이 거의 모두 캐시 쓰기). 청구액이 아닌 환산값.
# Sonnet 5.5·5.6은 같은 값, Opus 5.5·5.6도 같은 값이다. 5.6 모델은 문서 표의 5.6 행을 따랐다.
_SONNET_TIER = {"input": 4.00, "cached_input": 0.10, "output": 10.00}
_OPUS_TIER = {"input": 8.00, "cached_input": 0.20, "output": 20.00}
# Haiku 5.5는 프롬프트가 100,000토큰을 넘으면 그 호출의 모든 토큰에 더 높은 값을 쓴다(캐시 읽기·쓰기 토큰도 프롬프트 길이에 센다)
_HAIKU_SHORT = {"input": 0.20, "cached_input": 0.01, "output": 0.50}
_HAIKU_LONG = {"input": 1.00, "cached_input": 0.05, "output": 2.50}
_SONNET_PRICES = {"default": _SONNET_TIER, "long_context": {"threshold_tokens": 200_000, **_SONNET_TIER}}  # 문서상 긴 문맥 할증 없음(경계는 형식상 값)
_OPUS_PRICES = {"default": _OPUS_TIER, "long_context": {"threshold_tokens": 200_000, **_OPUS_TIER}}
_HAIKU_PRICES = {"default": _HAIKU_SHORT, "long_context": {"threshold_tokens": 100_001, **_HAIKU_LONG}}  # 문서는 "100,000 초과"이고 계산은 기준 이상이라 1을 더한다
CLAUDE_PRICES = {"sonnet": _SONNET_PRICES, "claude-sonnet-5-6": _SONNET_PRICES, "opus": _OPUS_PRICES, "claude-opus-5-6": _OPUS_PRICES,
                 "haiku": _HAIKU_PRICES}
# 별칭(sonnet·opus·haiku)은 지금 5.5 계열을 가리킨다(2026-12-29 실호출 확인). 가리키는 버전이 바뀌면 이 표와 reports/claude-provider를 다시 본다.
_EFFORTS = ("low", "medium", "high", "xhigh")  # 5단계 max도 호출은 되지만 설정·화면의 선택값에 없어 올리지 않는다

CLAUDE = ProviderSpec(
    name="claude-cli", kind="llm", auth="oauth",
    # 구독 로그인 경로에서 실호출로 확인한 모델과 강도만 올린다(reports/claude-provider)
    models=(ModelSpec("sonnet", "medium", None, ("low",)), ModelSpec("opus", "large", None, _EFFORTS), ModelSpec("haiku", "small", None, _EFFORTS, failure_effort="max"),  # max는 호출 확인(reports/claude-provider). 사용자 결정 2027-01-02
            ModelSpec("claude-opus-5-6", "large", None, ("low",)), ModelSpec("claude-sonnet-5-6", "medium", None, ("low",))),
    price_table="models.provider.CLAUDE_PRICES",
    cache="`claude` CLI가 정한다",
    builtin_search=True,  # `claude -p`의 내장 WebSearch 하나만 직접 호출을 허용한다(설정 tools.web.search_enabled가 켜져 있을 때)
    input_kinds=("text",),
    data_destination="Anthropic(대화와 파일이 Anthropic 서버로 전송됨). 보관·학습 정책은 Anthropic의 약관과 개인정보 처리방침에서 확인",
    error_classes={"401": "permanent", "400": "permanent", "403": "permanent", "429": "transient", "5xx": "transient"},
    model_aids=False,  # 사용자 결정(2027-01-02): Claude는 보강 없이 쓴다. 근거는 AppWorld 20문제 1회(맨 16, 단일 14)
)

REASONING_LABELS = {"minimal": "아주 낮음", "low": "낮음", "medium": "보통", "high": "높음", "xhigh": "아주 높음"}  # 화면 이름. 내부 값은 공급자 이름


def provider_of(model: str | None, default: str = "xai") -> str:
    """모델 이름을 선언한 공급자. 어느 선언에도 없으면 default."""
    for entry in PROVIDERS.entries():
        if any(m.name == model for m in entry.obj.models):
            return entry.name
    return default


def declared(provider: str) -> ProviderSpec | None:
    entry = PROVIDERS.get(provider)
    return entry.obj if entry is not None else None


def has_builtin_search(provider: str) -> bool:
    spec = declared(provider)
    return bool(spec and spec.builtin_search)


def has_model_aids(provider: str) -> bool:
    """이 공급자의 대화에 모델 성능 보강을 붙이는가. 선언이 없는 공급자는 붙인다."""
    spec = declared(provider)
    return spec is None or spec.model_aids


def accepts_image(provider: str) -> bool:
    """이미지 입력을 확인한 공급자인가(선언의 input_kinds)."""
    spec = declared(provider)
    return bool(spec and "image" in spec.input_kinds)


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
