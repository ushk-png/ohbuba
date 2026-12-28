"""비용이 늘어나는 확인(한도 연장, 맥락 상한 올리기)은 승인 방식이 대신 승인하지 않는다. 실제 게이트웨이, 가짜 모델."""

import pytest

from fakes import FakeClock
from ohbuba.gateway.base import ApprovalReply
from ohbuba.models.fake import text_response
from ohbuba.safety.approval import Card, action_hash
from ohbuba.safety.modes import AUTO, HIGH_ONLY, MEDIUM_UP
from test_limit_review import cfg as limit_cfg
from test_limit_review import last, reader, review, rig_for
from test_midrun_apply import _make_gw
from test_web_kernel import CAP, NO_COMPACT, _over_cap_steps, make
from test_web_kernel import cfg as web_cfg

pytestmark = pytest.mark.usefixtures("legacy_limits")


def _gateway(mode, approve):
    gw, web, tg = _make_gw(FakeClock())
    gw.approval_default = gw.approval_mode = mode
    gw._origin = "web"  # 알림이 갈 곳
    web.on_approval = tg.on_approval = lambda view: ApprovalReply(
        view.card_id, approve, user_id="web-local" if view.can_approve else "")
    return gw, web, tg


def _notices(gw, web):
    return [e for e in web.sent if "확인 카드를 띄우지 않고" in str(e.payload.get("text", ""))]


# ------------------------------------------------------------------ 한도 연장
def _limit_run(tmp_path, clock, gw):
    """자동 연장 1회를 다 쓴 뒤 카드로 묻는 흐름(review 방식)."""
    rig = rig_for(tmp_path, clock, [
        reader(clock, "a.txt", 3), reader(clock, "b.txt", 3), review(minutes=2), reader(clock, "c.txt", 3),
        review(minutes=2, evidence=("b.txt를 읽음",)), text_response("끝냈습니다"),
    ], limit_cfg(), gw)
    rig.kernel.handle("읽어줘")
    return rig


@pytest.mark.parametrize("mode", [HIGH_ONLY, MEDIUM_UP])
@pytest.mark.parametrize("approve", [True, False])
def test_limit_extension_asks_with_one_card(tmp_path, clock, mode, approve):
    gw, web, _ = _gateway(mode, approve)
    rig = _limit_run(tmp_path, clock, gw)
    assert [v.card.tool for v in web.views] == ["limit_extend"]
    if approve:
        assert last(rig).outcome == "answer" and "한도 연장(사용자 확인)" in last(rig).text
    else:
        assert last(rig).outcome == "paused" and "연장 확인을 받지 못했습니다" in last(rig).text


def test_limit_extension_in_auto_mode_stops_without_a_card(tmp_path, clock):
    gw, web, _ = _gateway(AUTO, True)
    rig = _limit_run(tmp_path, clock, gw)
    assert web.views == [] and _notices(gw, web) == []
    text = last(rig).text
    assert last(rig).outcome == "paused" and len(rig.sink.responses) == 1
    assert text.count("한도에 닿아 멈췄습니다: 자동 방식이라 묻지 않고 늘리지 않았습니다") == 1
    assert "/계속" in text and "한도 연장(사용자 확인)" not in text


# ------------------------------------------------------------------ 맥락 상한
def _context_run(tmp_path, monkeypatch, gw):
    monkeypatch.setattr("ohbuba.kernel.loop._own_size", lambda messages, tools: 10**9)
    rig, _ = make(tmp_path, _over_cap_steps(CAP + 5_000), approver=gw, general=False, config=web_cfg(**NO_COMPACT))
    rig.kernel.handle("무엇이든")
    return rig


@pytest.mark.parametrize("mode", [HIGH_ONLY, MEDIUM_UP])
@pytest.mark.parametrize("approve", [True, False])
def test_context_cap_asks_with_one_card(tmp_path, monkeypatch, mode, approve):
    gw, web, _ = _gateway(mode, approve)
    rig = _context_run(tmp_path, monkeypatch, gw)
    assert [v.card.tool for v in web.views] == ["context_limit"]
    out = rig.sink.responses[0]
    if approve:
        assert out.outcome == "answer" and len(rig.model.requests) == 2
    else:
        assert out.outcome == "error" and "작업 세트 상한" in out.text and len(rig.model.requests) == 1


def test_context_cap_in_auto_mode_stops_without_a_card(tmp_path, monkeypatch):
    gw, web, _ = _gateway(AUTO, True)
    rig = _context_run(tmp_path, monkeypatch, gw)
    out = rig.sink.responses[0]
    assert web.views == [] and _notices(gw, web) == [] and len(rig.model.requests) == 1
    assert out.outcome == "error" and out.text.count("자동 방식이라 묻지 않고 상한을 올리지 않았습니다") == 1
    assert "고위험만 확인" in out.text


# ------------------------------------------------------------------ 원격, 다른 확인
def _card(**kw):
    return Card(title="t", tool="x", command_text="c", impact="i", reversible="r", reasons=["z"],
                action_hash=action_hash("x", {}), args={}, **kw)


def test_a_telegram_task_can_approve_the_cost_card_on_the_phone(tmp_path):
    gw, web, tg = _gateway(HIGH_ONLY, True)
    gw._origin, web.on_approval = "telegram", None  # 답은 폰에서만 한다
    assert gw.ask(_card(spends=True))
    assert [v.can_approve for v in tg.views] == [True]


@pytest.mark.parametrize("mode", [HIGH_ONLY, AUTO])
def test_other_confirmations_are_still_approved_without_a_card(tmp_path, mode):
    """기억 저장 확인과 시험 명령 첫 실행의 동작은 바꾸지 않는다."""
    gw, web, _ = _gateway(mode, False)
    assert gw.ask(_card()) and web.views == []
