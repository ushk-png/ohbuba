"""작업대 상세 정리: 번호·접기, 순서, 내 메모, 한글 조합 중 엔터. 가짜 DOM에서 돌리며 실제 입력기는 쓰지 않는다."""

from __future__ import annotations

import pytest

from ohbuba import workbench
from test_workcard_ui import STATIC, _node, _screen

OPEN = "S.byClass('wc-open')[0].fire('click'); const d = () => S.ids['wc-detail'];"


def _card(items=(), **extra):
    return {"id": "t1", "title": "카드", "status": "doing", "updated_at": 1.0, "trashed_at": None, "next_step": None,
            "checklist": [{"text": t, "state": s} for t, s in items], "blocked": [], "log": [], "changes": [], "links": {}, **extra}


def _state(card, **extra):
    return {"tasks": [card], "drafts": [], "conversation_id": "", "conversations": {}, **extra}


def test_folding_hides_only_done_items_and_only_when_more_than_eight():
    many = _card([(f"끝 {i}", "done") for i in range(9)] + [("열림", "open"), ("제안", "suggested_done")])
    eight = _card([(f"끝 {i}", "done") for i in range(8)] + [("열림", "open")])
    out = _node("return [L.shownItems(D[0], true), L.shownItems(D[0], false).length, L.shownItems(D[1], true).length];",
                [many, eight])
    assert out == [[9, 10], 11, 9]  # 9개를 넘게 끝냈으면 접을 때 원래 인덱스만 남고, 8개까지는 접지 않는다


def test_done_items_stay_in_place_with_numbers_and_the_next_mark():
    card = _card([("첫", "done"), ("둘", "open"), ("셋", "done"), ("넷", "open")])
    out = _screen(OPEN + """
      const rows = S.byClass('wc-item', d());
      const r = {num: rows.map(x => S.byClass('wc-num', x)[0].textContent), sr: rows.map(x => S.byClass('wc-sr', x)[0].textContent),
                 text: rows.map(x => S.byClass('wc-edit', x)[0].textContent), next: rows.map(x => S.byClass('wc-nextmark', x).length)};
      S.byClass('wc-check', rows[2])[0].fire('click'); await S.tick();
      r.posts = S.posts.map(p => [p.op, p.index]); return r;""", _state(card))
    assert out["num"] == ["1.", "2.", "3.", "4."] and out["text"] == ["첫", "둘", "셋", "넷"]
    assert out["sr"][2] == "3번 할 일, 끝남" and out["sr"][1] == "2번 할 일"
    assert out["next"] == [0, 1, 0, 0]
    assert out["posts"] == [["check_toggle", 2]]


def test_folded_list_keeps_original_numbers_and_indexes():
    card = _card([(f"끝 {i}", "done") for i in range(9)] + [("열림", "open")])
    out = _screen(OPEN + """
      S.byClass('wc-donefold', d())[0].fire('click');
      const rows = S.byClass('wc-item', d());
      const r = {num: rows.map(x => S.byClass('wc-num', x)[0].textContent), button: S.byClass('wc-donefold', d())[0].textContent};
      S.byClass('wc-x', rows[0])[0].fire('click'); await S.tick();
      r.posts = S.posts.map(p => [p.op, p.index]); return r;""", _state(card))
    assert out == {"num": ["10."], "button": "끝낸 일 9개 펴기", "posts": [["check_delete", 9]]}


def test_sections_are_in_order_and_recent_work_shows_five_first():
    logs = [{"id": f"l{i}", "at": 1000.0 + i, "by": "user", "text": f"일{i}"} for i in range(7)]
    card = _card([("a", "open")], log=logs, blocked=[{"text": "이유"}], links={"conversations": [{"value": "c1"}]})
    out = _screen(OPEN + """
      const heads = () => S.find(n => n.tagName === 'H4', d()).map(n => n.textContent);
      const r = {heads: heads(), five: S.byClass('wc-log', S.byClass('wc-logsec', d())[0]).map(x => x.textContent),
                 folds: S.byClass('wc-fold', d()).map(x => S.find(n => n.tagName === 'STRONG', x)[0].textContent),
                 talk: S.byClass('wc-talk', d()).length};
      S.byClass('wc-logmore', d())[0].fire('click');
      r.all = S.byClass('wc-log', S.byClass('wc-logsec', d())[0]).length; return r;""",
                  _state(card, conversations={"c1": {"title": "대화", "ts": 1}}))
    assert out["heads"] == ["막힘·기다림", "할 일", "수행한 작업 내역", "내 메모"]
    assert out["five"] == ["일6", "일5", "일4", "일3", "일2"] and out["all"] == 7
    assert out["folds"] == ["연결된 대화·파일·링크", "목표", "끝나는 조건", "AI가 바꾼 것"] and out["talk"] == 1


def test_without_blocks_the_input_is_folded_and_empty_work_says_so():
    out = _screen(OPEN + """
      return {heads: S.find(n => n.tagName === 'H4', d()).map(n => n.textContent), text: d().textContent,
              first: S.find(n => n.tagName === 'STRONG', S.byClass('wc-fold', d())[0])[0].textContent,
              talk: S.byClass('wc-talk', d()).length};""", _state(_card()))
    assert "막힘·기다림" not in out["heads"] and out["first"] == "막힘·기다림 적기"
    assert "아직 수행한 작업이 없어요." in out["text"] and out["talk"] == 0


def test_notes_box_is_always_there_and_saves_once_on_leaving():
    out = _screen(OPEN + """
      const box = S.byClass('wc-notes', d())[0];
      const r = {value: box.value, rows: box.rows, max: box.maxLength};
      box.fire('blur'); await S.tick(); r.unchanged = S.posts.length;
      box.value = '새 메모'; box.fire('input'); box.fire('blur'); box.fire('blur'); await S.tick();
      r.posts = S.posts.map(p => [p.op, p.notes]); return r;""", _state(_card(notes="옛 메모")))
    assert out == {"value": "옛 메모", "rows": 4, "max": 4000, "unchanged": 0, "posts": [["update", "새 메모"]]}


def test_enter_during_composition_adds_nothing_and_the_next_enter_adds_once():
    out = _screen(OPEN + """
      const counts = [];
      async function type(input) {
        input.value = 'A 작업 시작';
        input.fire('keydown', {key: 'Enter', isComposing: true});
        input.fire('keydown', {key: 'Enter', keyCode: 229});
        await S.tick(); counts.push(S.posts.length);
        input.fire('keydown', {key: 'Enter', keyCode: 13});
        input.fire('keydown', {key: 'Enter', keyCode: 13});  // 칸이 비었으니 더 올라가지 않는다
        await S.tick();
      }
      for (const name of ['할 일 추가', '한 일 한 줄', '막힌 것 한 줄']) await type(d().querySelector("[data-add='" + name + "']"));
      await type(d().querySelector("[data-add='http(s):// 주소']"));
      S.find(n => n.getAttribute('aria-label') === '끝나는 조건 고치기', d())[0].fire('click');
      await type(d().querySelector("[data-add='기준 한 줄 추가']"));
      S.byClass('title', d())[0].fire('click');
      const title = S.find(n => n.getAttribute('aria-label') === '제목', d())[0];
      await type(title);
      return {counts, posts: S.posts.map(p => [p.op, p.text || p.value || p.title])};""", _state(_card()))
    assert [p[1] for p in out["posts"]] == ["A 작업 시작"] * 6
    assert [p[0] for p in out["posts"]] == ["check_add", "log_add", "blocked_add", "link_add", "done_add", "update"]
    assert out["counts"] == [0, 1, 2, 3, 4, 5]


def test_quick_search_ignores_enter_during_composition():
    out = _screen("""
      S.key('k', {metaKey: true});
      const q = S.ids['wc-cmd-q'];
      q.fire('keydown', {key: 'Enter', isComposing: true}); const during = S.ids['wc-cmd'].hidden;
      q.fire('keydown', {key: 'Enter'}); return {during, after: S.ids['wc-cmd'].hidden};""", _state(_card()))
    assert out == {"during": False, "after": True}


# 조합이 끝난 뒤에 Enter가 오는 브라우저: compositionend 직후의 엔터는 버리고, 조금 뒤의 평범한 엔터는 더한다
_IME_ORDER = """
      const sleep = () => new Promise(r => setTimeout(r, 130));
      async function type(input) {
        input.value = '조합 글';
        input.fire('compositionstart');
        input.fire('keydown', {key: 'Enter', keyCode: 13});  // 조합 중(표시 없는 브라우저)
        input.fire('compositionend');
        input.fire('keydown', {key: 'Enter', keyCode: 13});  // 조합이 끝난 직후
        await S.tick(); const early = S.posts.length;
        await sleep();
        input.fire('keydown', {key: 'Enter', keyCode: 13});
        await S.tick(); return [early, S.posts.length];
      }
"""


def test_enter_right_after_composition_ends_is_ignored_in_every_input():
    out = _screen(OPEN + _IME_ORDER + """
      const seen = [];
      seen.push(await type(d().querySelector("[data-add='할 일 추가']")));
      S.find(n => n.getAttribute('aria-label') === '끝나는 조건 고치기', d())[0].fire('click');
      seen.push(await type(d().querySelector("[data-add='기준 한 줄 추가']")));
      S.byClass('title', d())[0].fire('click');
      seen.push(await type(S.find(n => n.getAttribute('aria-label') === '제목', d())[0]));
      return {seen, posts: S.posts.map(p => p.op)};""", _state(_card()))
    assert out == {"seen": [[0, 1], [1, 2], [2, 3]], "posts": ["check_add", "done_add", "update"]}


def test_quick_search_ignores_enter_right_after_composition_ends():
    out = _screen("""
      S.key('k', {metaKey: true});
      const q = S.ids['wc-cmd-q'];
      q.fire('compositionstart'); q.fire('compositionend'); q.fire('keydown', {key: 'Enter'});
      const early = S.ids['wc-cmd'].hidden;
      await new Promise(r => setTimeout(r, 130));
      q.fire('keydown', {key: 'Enter'}); return {early, after: S.ids['wc-cmd'].hidden};""", _state(_card()))
    assert out == {"early": False, "after": True}


_ADD_LINK = """
      const sel = S.find(n => n.getAttribute('aria-label') === '관련 사항 종류', d())[0];
      const click = () => S.buttons('관련 사항 등록', d())[0].fire('click');
"""


def test_related_items_offer_three_kinds_and_each_can_be_added():
    chats = [{"id": "c1", "title": "이미 연결된 대화", "last_ts": 1}, {"id": "c2", "title": "선물 고민", "last_ts": 2}]
    state = _state(_card(links={"conversations": [{"value": "c1"}]}), __chats=chats)
    out = _screen(OPEN + _ADD_LINK + """
      const fold = S.byClass('wc-f-links', d())[0];
      fold.open = true; fold.fire('toggle'); await S.tick();
      const chat = S.byClass('wc-chatpick', d())[0];
      const r = {kinds: sel.children.map(o => [o.value, o.textContent]), chats: chat.children.map(o => o.value),
                 labels: chat.children.map(o => o.textContent), hidden: [chat.hidden]};
      click(); await S.tick(); r.empty = S.posts.length;
      chat.value = 'c2'; click(); await S.tick();
      for (const [kind, hint, value] of [['outputs', '~/… 경로', '~/문서/a.md'], ['urls', 'http(s):// 주소', 'https://example.com']]) {
        const now = S.find(n => n.getAttribute('aria-label') === '관련 사항 종류', d())[0];  // 등록하면 상세를 다시 그린다
        now.value = kind; now.fire('change');
        const input = d().querySelector("[data-add='" + hint + "']");
        r.hidden.push([S.byClass('wc-chatpick', d())[0].hidden, input.hidden, input.placeholder]);
        input.value = value; click(); await S.tick();
      }
      r.posts = S.posts.map(p => [p.op, p.kind, p.value]); return r;""", state)
    assert out["kinds"] == [["conversations", "관련 대화"], ["outputs", "파일"], ["urls", "링크"]]  # "관련 카드"는 없다
    assert out["chats"] == ["", "c2"] and out["labels"][1].startswith("선물 고민 · ")
    assert out["empty"] == 0
    assert out["hidden"] == [False, [True, False, "~/… 경로"], [True, False, "http(s):// 주소"]]
    assert out["posts"] == [["link_add", "conversations", "c2"], ["link_add", "outputs", "~/문서/a.md"],
                            ["link_add", "urls", "https://example.com"]]


def test_a_refused_link_shows_the_server_message():
    state = _state(_card(), __reject="링크는 http, https만 됩니다")
    out = _screen(OPEN + _ADD_LINK + """
      sel.value = 'urls'; sel.fire('change');
      d().querySelector("[data-add='http(s):// 주소']").value = 'ftp://x'; click(); await S.tick();
      return S.ids['wc-toast'].textContent;""", state)
    assert "링크는 http, https만 됩니다" in out


@pytest.mark.parametrize(("kind", "value", "message"), [
    ("urls", "ftp://example.com", "http, https만"), ("outputs", "/tmp/a.txt", "~/… 형식")])
def test_the_server_refuses_wrong_link_values(tmp_path, monkeypatch, kind, value, message):
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "oh"))
    tid = workbench.apply("create", {"title": "카드"})["tasks"][0]["id"]
    with pytest.raises(workbench.WorkbenchError, match=message):
        workbench.apply("link_add", {"id": tid, "kind": kind, "value": value})


@pytest.mark.parametrize("status", ["doing", "done"])
def test_memo_is_a_plain_always_visible_box_without_hint_text(status):
    out = _screen("""
      const group = S.byClass('wc-done-group')[0];
      if (group) { group.open = true; group.fire('toggle'); }  // 끝난 카드는 접힌 묶음 안에 있다
      """ + OPEN + """
      const box = S.byClass('wc-notes', d())[0];
      return {folded: !!box.closest('details'), hint: box.placeholder || '', label: box.getAttribute('aria-label'), rows: box.rows};""",
                  _state(_card(status=status)))
    assert out == {"folded": False, "hint": "", "label": "내 메모", "rows": 4}


def test_next_step_card_keeps_44px_hit_areas_while_the_button_looks_32px():
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    button = css[css.index(".workbench .wc-focus .wc-main-btn{"):].split("}")[0]
    assert "height:32px" in button and "position:relative" in button
    assert ".wc-focus .wc-main-btn::after{" in css and "top:-7px;bottom:-7px" in css  # 테두리 안 30px + 7px*2 = 44px
    assert "height:44px;transform:translateY(-50%)" in css  # [바꾸기]
    # 다른 곳의 모양 규칙이 이 카드에 섞이지 않게 이름이 겹치지 않는다(패널 머리의 .wc-top과 겹쳐 가운데로 몰린 일이 있었다)
    assert "wc-focus" not in (STATIC / "index.html").read_text(encoding="utf-8") and "\n.wc-focus{" not in css
    out = _screen(OPEN + """
      const top = S.byClass('wc-focus', d())[0];
      return {rows: top.children.map(x => x.className), foot: S.byClass('wc-focus-foot', top)[0].children.map(x => x.className),
              head: S.byClass('wc-focus-head', top)[0].children.map(x => x.textContent)};""", _state(_card([("할 일", "open")])))
    assert out == {"rows": ["wc-focus-head", "wc-big", "wc-pick", "wc-focus-foot"], "foot": ["wc-progress", "wc-main-btn"],
                   "head": ["다음 한 걸음", "바꾸기"]}
