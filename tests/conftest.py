from __future__ import annotations

import pytest

from fakes import FakeClock


@pytest.fixture(autouse=True)
def ohbuba_home(tmp_path, monkeypatch):
    """모든 시험은 임시 홈에서 돈다(실제 ~/.ohbuba를 건드리지 않음)."""
    home = tmp_path / "ohbuba_home"
    monkeypatch.setenv("OHBUBA_HOME", str(home))
    monkeypatch.setenv("OHBUBA_NO_BROWSER", "1")  # 시험이 실제 브라우저를 열지 않는다
    return home


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def legacy_limits(monkeypatch):
    """한도 시뮬레이션 시험용: 기본값이 넉넉해지기 전의 값(15분·절대 25분·$5·유예 수준 1)으로 되돌린다.
    새 기본값 자체는 test_limit_decisions의 기본값 시험이 따로 확인한다."""
    from ohbuba import config as cfg

    limits = cfg.DEFAULTS["limits"]
    grace = limits["grace"]
    monkeypatch.setitem(cfg.DEFAULTS, "run_time_limit_min", 15)
    monkeypatch.setitem(limits, "hard_max_minutes", 25)
    monkeypatch.setitem(limits, "interactive_cost_usd", 5)
    monkeypatch.setitem(grace, "level_interactive", 1)
    old = {"1": (1, 1.5, 1.5, 1.5), "2": (2, 2.0, 2.0, 2.0), "3": (3, 2.5, 3.0, 2.5)}
    for level, (ext, tx, cx, sx) in old.items():
        monkeypatch.setitem(grace["levels"], level, {"max_extensions": ext, "time_x": tx, "cost_x": cx, "steps_x": sx})
