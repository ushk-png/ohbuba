"""공개 가격표로 호출 하나의 환산 비용을 계산한다. 청구액이 아니다."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Tier:
    input: float
    cached_input: float
    output: float


@dataclass(frozen=True)
class PriceTable:
    default: Tier
    long_context: Tier
    threshold_tokens: int


def _rate(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return float(value)


def _tier(raw: object) -> Tier | None:
    if not isinstance(raw, dict):
        return None
    inp, cached, out = (_rate(raw.get("input")), _rate(raw.get("cached_input")), _rate(raw.get("output")))
    if inp is None or cached is None or out is None:
        return None
    return Tier(inp, cached, out)


def _threshold(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    return int(value)


def parse_price_table(raw: object) -> PriceTable | None:
    """비어 있거나 형식이 틀리면 None. 그때는 하루 상한을 적용하지 않는다."""
    if not isinstance(raw, dict):
        return None
    default = _tier(raw.get("default"))
    long_raw = raw.get("long_context")
    if default is None or not isinstance(long_raw, dict):
        return None
    long_tier = _tier(long_raw)
    threshold = _threshold(long_raw.get("threshold_tokens"))
    if long_tier is None or threshold is None:
        return None
    return PriceTable(default, long_tier, threshold)


def call_cost_usd(
    input_tokens: int | None,
    cached_tokens: int | None,
    output_tokens: int | None,
    table: PriceTable,
    *,
    search_calls: int | None = None,
    search_usd_per_call: float = 0.0,
) -> float | None:
    """프롬프트 토큰(입력, 캐시 포함)이 기준 이상이면 그 호출의 모든 토큰에 long_context 요금을 쓴다.

    공급자 내장 검색은 보고된 호출 횟수에 1회당 환산액(공개 단가)을 곱해 더한다.
    출력 토큰을 모르면 0으로 넣어 하한을 낸다. 장부는 그 호출을 미집계로 함께 센다(observe.record_call)."""
    if isinstance(input_tokens, bool) or not isinstance(input_tokens, int) or input_tokens < 0:
        return None
    cached = 0 if cached_tokens is None else cached_tokens
    output = 0 if output_tokens is None else output_tokens
    if (
        isinstance(cached, bool)
        or not isinstance(cached, int)
        or cached < 0
        or isinstance(output, bool)
        or not isinstance(output, int)
        or output < 0
    ):
        return None
    tier = table.long_context if input_tokens >= table.threshold_tokens else table.default
    uncached = max(input_tokens - cached, 0)
    tokens_usd = (uncached * tier.input + cached * tier.cached_input + output * tier.output) / 1_000_000
    searches = search_calls if isinstance(search_calls, int) and not isinstance(search_calls, bool) and search_calls > 0 else 0
    return tokens_usd + searches * search_usd_per_call
