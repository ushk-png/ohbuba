"""2F-6b G3: 예약 실행의 비용·단계 상한 메시지에 엉뚱한 `$`가 없다. 판정은 그대로다."""

from __future__ import annotations

from types import SimpleNamespace

from fakes import make_rig


def _ending(tmp_path, monkeypatch, *, max_cost=None, max_steps=None, spent=0.0, tool_uses=0):
    rig = make_rig(tmp_path, [])
    kernel = rig.kernel
    kernel._unattended = SimpleNamespace(max_cost_usd=max_cost, max_steps=max_steps, cost_reason="1회 비용 상한",
                                         stop_reason=None, grace_level=0)
    monkeypatch.setattr(kernel._observer, "spend_usd_for_run", lambda run_id: spent)
    run = SimpleNamespace(run_id=1, tool_uses=tool_uses, granted=SimpleNamespace(amount=lambda kind: 0),
                          final_turn=False)
    return kernel._unattended_limit(run)


def test_cost_limit_message_has_one_dollar_sign_per_amount(tmp_path, monkeypatch):
    ending = _ending(tmp_path, monkeypatch, max_cost=1.0, spent=1.25)
    assert ending.run_status == "cost_limit"
    assert ending.error.why == ("이번 예약 실행의 환산 비용 $1.2500이(가) 1회 비용 상한 $1.00 이상입니다"
                                "(실패한 호출 포함, 공개 가격표 환산값).")


def test_step_limit_message_has_no_dollar_sign(tmp_path, monkeypatch):
    ending = _ending(tmp_path, monkeypatch, max_steps=3, tool_uses=3)
    assert ending.run_status == "step_limit"
    assert ending.error.why == "이번 예약 실행이 도구를 3번 불러 단계 수 상한 3에 닿았습니다."


def test_under_the_limits_nothing_stops(tmp_path, monkeypatch):
    assert _ending(tmp_path, monkeypatch, max_cost=1.0, max_steps=3, spent=0.99, tool_uses=2) is None
