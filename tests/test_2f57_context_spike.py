"""2F-57 PR 2: 맥락 상한은 보고 입력 토큰만이 아니라 우리가 보내는 대화의 크기로도 본다.

가짜 공급자. 실제 모델 호출 없음.
"""

from __future__ import annotations

import json

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import Config
from ohbuba.kernel import stopreason
from ohbuba.models.fake import text_response, tool_response

SPIKE = 122_416  # 2F-53 기준선 A3에서 상한 120,000을 넘긴 보고값


def _config(**context):
    raw = Config().raw
    raw["context"].update({"auto_compact_tokens": 1_000_000, **context})  # 자동 압축이 끼지 않게
    return Config(raw=raw)


def _rig(tmp_path, reported, *, config=None, approver=None):
    steps = [tool_response(("files_search", {"pattern": "x"}), input_tokens=reported), text_response("이어서 끝")]
    return make_rig(tmp_path, steps, config=config or _config(), approver=approver or ScriptedApprover(False))


def _events(rig, kind):
    return [r["detail"] for r in rig.observer.rows("events") if r["kind"] == kind]


def _stopped_for_context(rig):
    assert len(rig.model.requests) == 1 and rig.sink.responses[0].outcome == "error"
    records = [json.loads(d) for d in _events(rig, stopreason.EVENT_KIND)]
    assert [r["reason"] for r in records] == ["context_limit"]
    assert records[0]["setting"] == "context.working_set_max_tokens"


def test_spike_with_a_small_conversation_continues_without_a_card_or_new_text(tmp_path):
    approver = ScriptedApprover(False)
    rig = _rig(tmp_path, SPIKE, approver=approver)
    rig.kernel.handle("무엇이든")
    assert rig.sink.responses[0].outcome == "answer" and len(rig.model.requests) == 2
    assert approver.cards == [] and "맥락" not in rig.sink.responses[0].status
    assert _events(rig, stopreason.EVENT_KIND) == []
    (event,) = _events(rig, "context_spike")
    assert event.startswith(f"reported={SPIKE},own_est=") and event.endswith("cap=120000")


def test_large_conversation_below_the_cap_but_above_the_margin_stops(tmp_path):
    rig = _rig(tmp_path, SPIKE)
    rig.session.conversation += [{"role": "user", "content": "가" * 90_000},  # 지난 대화: 추정이 상한의 70%(84,000)를 넘는다
                                 {"role": "assistant", "content": "답"}]
    rig.kernel.handle("무엇이든")
    _stopped_for_context(rig)
    assert _events(rig, "context_spike") == []


@pytest.mark.parametrize("own", [120_001, None], ids=["over_cap", "unavailable"])
def test_over_cap_or_unknown_estimate_stops(tmp_path, monkeypatch, own):
    monkeypatch.setattr("ohbuba.kernel.loop._own_size", lambda messages, tools: own)
    rig = _rig(tmp_path, SPIKE)
    rig.kernel.handle("무엇이든")
    _stopped_for_context(rig)


def test_estimate_is_unavailable_with_images_or_unserializable_content():
    from ohbuba.kernel.loop import _own_size

    plain = [{"role": "user", "content": "안녕"}]
    assert _own_size(plain, []) > 0
    assert _own_size([{"role": "user", "content": "화면", "x_images": ["shot.png"]}], []) is None
    assert _own_size([{"role": "user", "content": object()}], []) is None


def test_below_the_cap_is_unchanged(tmp_path):
    rig = _rig(tmp_path, 1_000)
    rig.kernel.handle("무엇이든")
    assert rig.sink.responses[0].outcome == "answer" and _events(rig, "context_spike") == []


def test_daily_budget_still_stops_after_a_spike(tmp_path):
    config = _config()
    config.raw["budget"]["daily_usd"] = 0.0001
    rig = _rig(tmp_path, SPIKE, config=config)
    rig.kernel.handle("무엇이든")
    assert len(rig.model.requests) == 1 and rig.observer.rows("runs")[0]["status"] == "budget_limit"
