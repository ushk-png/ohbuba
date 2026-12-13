"""가격표 경계값, 캐시 포함 비용, 잘못된 가격표."""

from __future__ import annotations

import pytest

from ohbuba.config import DEFAULTS, Config
from ohbuba.pricing import call_cost_usd, parse_price_table

# 손으로 계산한 기본 구간: 입력 1,000(캐시 400) 출력 50.
# (600×2 + 400×0.5 + 50×6) / 1_000_000 = 0.0017
HAND_DEFAULT = 0.0017
# 정확히 200,000은 긴 맥락: (150,000×4 + 50,000×1 + 10×12) / 1_000_000 = 0.65012
HAND_LONG = 0.65012


def table():
    parsed = parse_price_table(DEFAULTS["budget"]["prices_usd_per_mtok"])
    assert parsed is not None
    return parsed


def test_threshold_is_inclusive_at_200000():
    prices = table()
    assert prices.threshold_tokens == 200_000
    below = call_cost_usd(199_999, 0, 0, prices)
    exact = call_cost_usd(200_000, 0, 0, prices)
    assert below == pytest.approx(199_999 * 2.00 / 1_000_000)
    assert exact == pytest.approx(200_000 * 4.00 / 1_000_000)
    assert below != pytest.approx(exact)


def test_cached_input_matches_hand_calculation():
    prices = table()
    assert call_cost_usd(1_000, 400, 50, prices) == pytest.approx(HAND_DEFAULT)
    assert call_cost_usd(200_000, 50_000, 10, prices) == pytest.approx(HAND_LONG)


def test_missing_usage_is_not_priced():
    prices = table()
    assert call_cost_usd(None, 0, 10, prices) is None
    assert call_cost_usd(100, None, None, prices) == pytest.approx(100 * 2.00 / 1_000_000)


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {},
        {"default": {"input": 2, "cached_input": 0.5}},
        {"default": {"input": -1, "cached_input": 0.5, "output": 6}, "long_context": {}},
        {
            "default": {"input": True, "cached_input": 0.5, "output": 6},
            "long_context": {"threshold_tokens": 200_000, "input": 4, "cached_input": 1, "output": 12},
        },
        {
            "default": {"input": 2, "cached_input": 0.5, "output": 6},
            "long_context": {"threshold_tokens": 0, "input": 4, "cached_input": 1, "output": 12},
        },
        {
            "default": {"input": 2, "cached_input": 0.5, "output": 6},
            "long_context": {"input": 4, "cached_input": 1, "output": 12},
        },
    ],
)
def test_empty_or_malformed_price_table_is_rejected(raw):
    assert parse_price_table(raw) is None
    config = Config({"budget": {"prices_usd_per_mtok": raw}})
    assert config.price_table() is None
