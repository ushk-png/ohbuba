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
