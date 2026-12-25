"""작업창 목록 묶음(내 확인 필요·진행 중·나중에·끝남)과 카드 한 줄 설명의 계산. node로 돌린다."""

from __future__ import annotations

from test_workcard_ui import _node


def _card(**kw):
    return {"id": "t", "title": "제목", "status": "todo", "checklist": [], "blocked": [], "updated_at": 0, **kw}


def _run(expr, cards):
    return _node(f"const data = D; return {expr};", cards)


STUCK = [{"text": "지울 폴더를 정해야 해요"}]


def test_group_of_each_card():
    cards = [_card(status="doing"), _card(status="todo"), _card(status="waiting"), _card(status="done"),
             _card(status="doing", blocked=STUCK), _card(status="waiting", blocked=STUCK), _card(status="todo", blocked=STUCK),
             _card(status="done", blocked=STUCK)]
    got = _run("data.map(L.groupKey)", cards)
    # 막힌 것이 있는 카드는 "나중에"·"진행 중"으로 가지 않는다. 끝난 카드는 막힌 기록이 남아도 끝남이다
    assert got == ["doing", "later", "later", "done", "attention", "attention", "attention", "done"]


def test_trashed_cards_are_left_out_and_each_group_is_newest_first():
    cards = [_card(id="old", updated_at=1), _card(id="new", updated_at=2), _card(id="gone", trashed_at=3)]
    got = _run("Object.fromEntries(Object.entries(L.groupCards(data)).map(([k, v]) => [k, v.map(t => t.id)]))", cards)
    assert got == {"attention": [], "doing": [], "later": ["new", "old"], "done": []}


def test_one_line_description_by_status():
    todo = [{"text": "표 3 합계 맞추기", "state": "open"}]
    cards = [_card(status="doing", checklist=todo), _card(blocked=STUCK), _card(status="waiting", waiting_for="거래처 답장"),
             _card(topic="여행 일정 비교"), _card(status="done")]
    assert _run("data.map(L.cardLine)", cards) == [
        "다음 · 표 3 합계 맞추기", "막힘 · 지울 폴더를 정해야 해요", "기다리는 중 · 거래처 답장", "할 일 · 여행 일정 비교", ""]
