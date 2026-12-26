"""하네스 1-1c: 추론 강도 선택. 선언에 없으면 값을 보내지 않고, 열려 있으면 예약 실행만 medium이다. 가짜 모델."""

from __future__ import annotations

from dataclasses import replace

import pytest

from fakes import make_rig
from ohbuba.models import provider
from ohbuba.models.fake import text_response
from ohbuba.safety.scope import is_protected_key

SPEC = provider.GROK.models[0]


@pytest.fixture()
def closed(monkeypatch):
    spec = replace(SPEC, reasoning=())
    monkeypatch.setattr(provider, "model_catalog", lambda name: [spec])


def _sent(tmp_path, *, scheduled=False, effort="", config=None):
    rig = make_rig(tmp_path, [text_response("답")])
    if config:
        rig.kernel._config.raw["reasoning"] = config
    if scheduled:
        rig.session.kind = "scheduled"
    if effort:
        rig.kernel.choose_model(rig.kernel.model_name, effort)
    rig.kernel.handle("안녕")
    return rig.model.requests[0].reasoning_effort


def test_declared_values_are_open():
    assert SPEC.name == "grok-4.7" and SPEC.reasoning == ("low", "medium", "high", "xhigh")  # "none"은 400 오류라 없다
    assert provider.check_model_choice("xai", SPEC.name, "high") is None
    assert provider.check_model_choice("xai", SPEC.name, "none") is not None


@pytest.mark.parametrize("scheduled", [False, True])
def test_closed_catalog_sends_no_effort(tmp_path, closed, scheduled):
    assert _sent(tmp_path, scheduled=scheduled, config={"scheduled": "medium"}) == ""


@pytest.mark.parametrize(("scheduled", "effort", "sent"), [
    (False, "", ""), (True, "", "medium"), (False, "low", "low"), (True, "xhigh", "xhigh"),
])
def test_opened_catalog(tmp_path, scheduled, effort, sent):
    assert _sent(tmp_path, scheduled=scheduled, effort=effort) == sent


def test_scheduled_start_follows_settings(tmp_path):
    assert _sent(tmp_path, scheduled=True, config={"scheduled": "low"}) == "low"


def test_change_applies_from_the_next_message(tmp_path):
    rig = make_rig(tmp_path, [text_response("하나"), text_response("둘")])
    rig.kernel.handle("하나")
    rig.kernel.choose_model(rig.kernel.model_name, "low")
    rig.kernel.handle("둘")
    assert [r.reasoning_effort for r in rig.model.requests] == ["", "low"]


def test_labels_and_protection():
    assert set(SPEC.reasoning) <= set(provider.REASONING_LABELS)
    assert is_protected_key("reasoning.scheduled")
