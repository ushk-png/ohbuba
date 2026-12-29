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


@pytest.fixture(autouse=True)
def no_real_claude(monkeypatch):
    """시험은 이 컴퓨터의 claude를 부르지 않는다(설치되지 않은 것으로 본다). 필요한 시험은 가짜 실행기를 넣는다."""
    from ohbuba.models import claude_cli

    monkeypatch.setattr(claude_cli, "find_claude", lambda: None)


@pytest.fixture(autouse=True)
def no_intent_reminder(request):
    """대본 모델(FakeModel)은 intent_set을 부르지 않아, "기록 없는 첫 쓰기를 한 번 되돌리기"가 있으면 대본이 어긋난다.
    그 되돌림만 끈다(도구·지시문·숨은 줄 처리는 켜진 채다). 되돌림은 @pytest.mark.intent_reminder 시험이 확인한다."""
    if "intent_reminder" in request.keywords:
        yield
        return
    from ohbuba.kernel import intent_hooks

    with pytest.MonkeyPatch.context() as patch:  # 시험이 monkeypatch.undo()를 불러도 남게 따로 둔다
        patch.setattr(intent_hooks, "hold_writes", lambda *args: frozenset())
        yield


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


@pytest.fixture
def confirm_high(monkeypatch):
    """옛 '고위험만 확인' 카드 규칙(지금의 '중위험까지 확인')으로 게이트와 게이트웨이를 돌린다.

    카드 자체(내용, 거절, 해시 잠금, 규칙 버튼 등)를 시험하는 모듈이 쓴다. 지금 '고위험만 확인'이 무엇을 묻지 않는지는
    test_mode_shift가 따로 본다."""
    from ohbuba.safety import modes
    from ohbuba.safety.gate import SafetyGate

    real = SafetyGate._mode

    def shifted(self):
        mode = real(self)
        return modes.MEDIUM_UP if mode == modes.HIGH_ONLY else mode

    real_hint = SafetyGate.mode_hint

    def hint(self):
        if real(self) == modes.MEDIUM_UP:
            real_hint(self)

    monkeypatch.setattr(SafetyGate, "_mode", shifted)
    monkeypatch.setattr(SafetyGate, "mode_hint", hint)
    monkeypatch.setattr(modes, "legacy_level", lambda mode: "all" if mode == modes.AUTO else "few")


@pytest.fixture
def confirm_medium(monkeypatch, confirm_high):
    """에이전트가 만든 중위험 호출에도 카드를 띄운다(없어진 옛 '중위험까지 확인' 규칙).

    파일 수정·사용자 도구 호출 카드로 카드 내용·허용 규칙·작업 범위 같은 카드 처리를 시험하는 곳만 쓴다. 실제 어느 승인 방식도
    이렇게 묻지 않는다(test_mode_shift)."""
    from ohbuba.safety import modes

    real = modes.decide

    def decide(tier, user_request, mode):
        if tier is modes.Tier.MEDIUM and not user_request and mode == modes.MEDIUM_UP:
            return modes.Action.CARD
        return real(tier, user_request, mode)

    monkeypatch.setattr(modes, "decide", decide)
