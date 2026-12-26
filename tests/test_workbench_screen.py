"""작업창 화면: 완료 확인 창, 목록의 체크 버튼, 상태 글자 한 번, 보호 규칙. workbench.js를 가짜 DOM에서 돌린다."""

from __future__ import annotations

from test_workcard_ui import _screen


def _card(cid="t1", status="doing", items=(("첫 일", "open"),), **extra):
    return {"id": cid, "title": f"카드 {cid}", "status": status, "updated_at": 1.0, "trashed_at": None, "next_step": None,
            "checklist": [{"text": t, "state": s} for t, s in items], "blocked": [], "log": [], "changes": [], "links": {}, **extra}


def _state(*cards):
    return {"tasks": list(cards), "drafts": [], "conversation_id": "", "conversations": {}}


OPEN = "S.byClass('wc-open')[0].fire('click'); const d = S.ids['wc-detail'];"
FINISH = OPEN + "S.byClass('wc-finish', d)[0].fire('click'); await S.tick();"
ASKED = "({dialog: S.find(n => n.getAttribute('role') === 'alertdialog', d).map(n => n.textContent), posts: S.posts.map(p => p.op)})"


def test_finish_asks_once_when_items_are_left_and_cancel_is_the_default():
    out = _screen(FINISH + f"""
      const first = {ASKED};
      first.focused = S.byClass('wc-no', d)[0] === S.doc.activeElement;
      S.byClass('wc-ask-back', d)[0].fire('keydown', {{key: 'Escape'}}); await S.tick();
      const escaped = {ASKED};
      S.byClass('wc-finish', d)[0].fire('click'); S.byClass('wc-yes', d)[0].fire('click'); await S.tick();
      return {{first, escaped, after: {ASKED}}};""", _state(_card(items=(("a", "open"), ("b", "open")))))
    assert "남은 일이 2개 있어요. 그래도 끝낼까요?" in out["first"]["dialog"][0] and out["first"]["posts"] == []
    assert out["first"]["focused"] is True  # 기본 선택은 "취소"
    assert out["escaped"] == {"dialog": [], "posts": []}
    assert out["after"]["posts"] == ["complete"]


def test_finish_does_not_ask_when_nothing_is_left():
    for items in ((("a", "done"),), ()):
        out = _screen(FINISH + f"return {ASKED};", _state(_card(items=items)))
        assert out == {"dialog": [], "posts": ["complete"]}, items


def test_only_cards_in_progress_have_the_check_button_in_the_list():
    cards = [_card("a"), _card("b", "todo"), _card("c", "waiting"), _card("d", blocked=[{"text": "막힘 이유"}])]
    out = _screen("return S.byClass('wc-quick').map(b => b.getAttribute('aria-label'));", _state(*cards))
    assert out == ["다음 한 걸음 끝냄"]


def test_status_words_of_blocked_and_waiting_cards_appear_only_in_the_pill():
    for card, word, reason in ((_card(blocked=[{"text": "폴더를 정해야 해요"}]), "막힘", "폴더를 정해야 해요"),
                               (_card(status="waiting", waiting_for="거래처 답장"), "기다리는 중", "거래처 답장")):
        out = _screen(OPEN + "return {pill: S.byClass('wc-status', d)[0].children.filter(c => c.tagName === 'SPAN')"
                      ".map(c => c.textContent).join(''), top: S.byClass('wc-next', d)[0].textContent, "
                      "label: S.byClass('wc-label', S.byClass('wc-next', d)[0]).length};", _state(card))
        assert out["pill"] == word and word not in out["top"] and reason in out["top"] and out["label"] == 0


def test_the_request_is_read_only_and_criteria_are_edited_only_after_the_user_asks():
    card = _card(request="처음 요청", done_when=["합계가 맞다"])
    out = _screen(OPEN + """
      const before = {ask: S.byClass('wc-edit', S.byClass('wc-f-ask', d)[0]).length,
                      crit: S.byClass('wc-edit', S.byClass('wc-done-when', d)[0]).length, head: S.byClass('wc-f-ask', d)[0].textContent};
      S.find(n => n.getAttribute('aria-label') === '끝나는 조건 고치기', d)[0].fire('click');
      before.after = S.byClass('wc-edit', S.byClass('wc-done-when', d)[0]).length;
      before.posts = S.posts.length;
      return before;""", _state(card))
    assert out["ask"] == 0 and "고칠 수 없어요" in out["head"] and out["crit"] == 0 and out["after"] == 1
    assert out["posts"] == 0  # 화면을 열고 펴는 것만으로는 아무것도 쓰지 않는다(완료도 누를 때만)
