"""모델 공급자 인터페이스와 능력 선언. 지금은 Grok(xAI) 하나만 등록한다.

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


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    kind: str  # llm
    auth: str  # oauth / api_key
    models: tuple[ModelSpec, ...]
    price_table: str  # 가격표(구간별 단가, 검색 단가)가 있는 설정 경로. 공급자별로 두고 하루 상한은 합계에 적용
    cache: str  # 캐시 방식(키, 유지 시간)
    builtin_search: bool
    input_kinds: tuple[str, ...]  # text / image / audio
    data_destination: str  # 내용이 나가는 곳(운영 주체와 보관·학습 정책을 확인할 곳)
    error_classes: dict[str, str]  # 오류 → transient(일시적) / permanent(영구)


GROK = ProviderSpec(
    name="xai", kind="llm", auth="oauth",
    models=(ModelSpec("grok-4.7", "large", None),),
    price_table="budget.prices_usd_per_mtok",
    cache="요청 머리글 x-grok-conv-id(세션마다 하나로 고정). 유지 시간은 공급자 정책",
    builtin_search=True,
    input_kinds=("text",),  # 이미지 입력 지원 여부는 C5에서 확인하고 갱신한다
    data_destination="xAI(대화와 파일이 xAI 서버로 전송됨). 보관·학습 정책은 xAI의 약관과 개인정보 처리방침에서 확인",
    error_classes={"401": "permanent", "400": "permanent", "403": "permanent", "429": "transient", "5xx": "transient"},
)

PROVIDERS = Registry("provider")
PROVIDERS.register("xai", GROK, security=SecurityDecl(trust="medium", risk="medium", remote_changeable=False))
