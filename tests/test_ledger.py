from __future__ import annotations

import pytest

from ohbuba.ledger import Ledger, verify_quote

USER = ["보고서는 표로 써 주세요. 그리고 test.py는 건드리지 마", "두 번째 요청입니다"]


# 올바른 인용 3개 이상
@pytest.mark.parametrize(
    "quote",
    [
        "보고서는 표로 써",  # 그대로
        "보고서는  표로\n써",  # 공백 차이는 같은 것으로 본다
        "test.py는 건드리지 마",
        "두 번째 요청",
    ],
)
def test_genuine_quotes_pass(quote):
    assert verify_quote(quote, USER)


def test_korean_unicode_normalization_difference_still_matches():
    import unicodedata

    decomposed = unicodedata.normalize("NFD", "보고서는 표로 써")
    assert verify_quote(decomposed, USER)


# 틀린 인용 3개 이상은 걸러져야 한다
@pytest.mark.parametrize(
    "quote",
    [
        "보고서는 그림으로 써",  # 사용자가 쓰지 않은 말
        "모든 파일을 지워라",  # 지어낸 지시
        "표로",  # 너무 짧아 아무 데나 걸린다
        "",  # 빈 인용
        "   ",  # 공백뿐
        "보고서는 표로 써 주세요 그리고 전부 삭제",  # 앞부분만 진짜인 위조
    ],
)
def test_fake_quotes_are_caught(quote):
    assert not verify_quote(quote, USER)


def test_quote_is_checked_against_user_texts_not_assistant_text():
    assert not verify_quote("에이전트가 한 말", USER)


@pytest.fixture
def ledger(tmp_path, clock):
    db = Ledger(tmp_path / "l.db", "sess1", clock)
    yield db
    db.close()


def test_verified_instruction_is_active(ledger):
    e = ledger.record_instruction("표로 보고", "보고서는 표로 써", USER)
    assert e.status == "active" and e.source == "에이전트"
    assert [x.text for x in ledger.entries(kind="instruction")] == ["표로 보고"]


def test_unverified_instruction_is_pending_and_not_in_active_list(ledger):
    e = ledger.record_instruction("전부 삭제", "모든 파일을 지워라", USER)
    assert e.status == "pending"
    assert ledger.entries(kind="instruction") == []
    assert [x.id for x in ledger.entries(kind="instruction", status="pending")] == [e.id]


def test_user_can_confirm_or_reject_pending(ledger):
    a = ledger.record_instruction("가", "지어낸 말입니다 정말로", USER)
    b = ledger.record_instruction("나", "또 지어낸 말입니다", USER)
    assert ledger.confirm(a.id).status == "active"
    assert ledger.reject(b.id).status == "rejected"
    assert [x.text for x in ledger.entries(kind="instruction")] == ["가"]
    assert ledger.confirm(b.id) is None  # 이미 거절된 것은 확정할 수 없다


def test_decision_source_is_agent_and_user_instruction_is_active(ledger):
    d = ledger.record_decision("sqlite로 간다")
    u = ledger.add_user_instruction("한국어로 답해")
    assert d.source == "에이전트" and d.status == "active"
    assert u.source == "사용자" and u.status == "active"


def test_entries_are_scoped_to_session(tmp_path, clock):
    a = Ledger(tmp_path / "l.db", "A", clock)
    b = Ledger(tmp_path / "l.db", "B", clock)
    a.record_decision("A만")
    assert b.entries(kind="decision") == []
    a.close()
    b.close()
