"""작업카드 단계 3(Rev 2.57, 2F-34) 시험: 붙여 넣기와 이어가기. 임시 HOME, 모델 호출 없음.

통과 기준 6(붙여 넣은 요약 → 항목마다 외부 표시, 같은 작업은 더하고 아니면 새 카드와 "비슷한 카드" 칩),
13(새 쓰기 길 보호), 그리고 [합치기]·[채택]·[이어서 작업](누를 때만, 자동 시작 없음)과 외부 표시 유지.
"""

from __future__ import annotations

import json
import time

import pytest

from ohbuba import workbench
from test_workcard_ui import _node, _screen, _state


@pytest.fixture
def home(tmp_path, monkeypatch):
    oh = tmp_path / "home" / ".ohbuba"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("OHBUBA_HOME", str(oh))
    return oh


def _task(tid):
    return next(t for t in workbench.load()["tasks"] if t["id"] == tid)


# ---------------------------------------------------------------- [합치기]
def _pair():
    target = workbench.ai_create(title="보고서 정리", goal="분기 보고서", todo="표 고치기\n그림 넣기")["id"]
    workbench.apply("update", {"id": target, "notes": "내 메모"})
    source = workbench.ai_create(title="보고서 초안", done="자료 모음", todo="결론 쓰기", blocked="숫자 확인 기다림",
                                 external=True)["id"]
    workbench.apply("link_add", {"id": source, "kind": "urls", "value": "https://example.com/a"})
    workbench.apply("check_toggle", {"id": source, "index": 0})
    return target, source


def test_merge_adds_without_overwriting_and_keeps_external_marks(home):
    target, source = _pair()
    workbench.apply("focus", {"id": source})
    state = workbench.apply("merge", {"id": source, "into": target})
    t = _task(target)
    assert t["title"] == "보고서 정리" and t["summary"] == "분기 보고서" and t["notes"] == "내 메모"  # 덮어쓰지 않음
    assert [(c["text"], c["state"], c["external"]) for c in t["checklist"]] == [
        ("표 고치기", "open", False), ("그림 넣기", "open", False), ("결론 쓰기", "done", True)]
    assert [(e["text"], e.get("external_text")) for e in t["log"]] == [("자료 모음", True)]
    assert [(e["text"], e.get("external_text")) for e in t["blocked"]] == [("숫자 확인 기다림", True)]
    assert t["links"]["urls"] == [{"value": "https://example.com/a", "external_text": True}]
    assert t["external_text"] is True  # 외부 글이 들어왔으니 카드도 외부 표시
    assert _task(source)["trashed_at"] is not None  # 지우지 않고 휴지통
    assert state["current"] == target  # 지금 작업이던 카드가 합쳐지면 대상으로
    assert "'보고서 초안' 카드를 합쳤습니다" in state["notice"]
    change = t["changes"][-1]
    assert change["kind"] == "merge" and change["by"] == "user" and change["from"] == source
    ids = {c["id"] for c in t["checklist"]} | {e["id"] for e in t["log"]}
    assert not ids & {c["id"] for c in _task(source)["checklist"]}  # 줄은 새 번호로 복사


def test_merge_undo_takes_the_lines_back_and_restores_the_merged_card(home):
    target, source = _pair()
    workbench.apply("merge", {"id": source, "into": target})
    change_id = _task(target)["changes"][-1]["id"]
    workbench.apply("check_toggle", {"id": target, "index": 2})  # 합친 뒤 사용자가 옮겨 온 줄을 건드려도
    state = workbench.apply("undo", {"id": target, "change_id": change_id})
    t = _task(target)
    assert [c["text"] for c in t["checklist"]] == ["표 고치기", "그림 넣기"]
    assert t["log"] == [] and t["blocked"] == []
    s = _task(source)
    assert s["trashed_at"] is None and [c["text"] for c in s["checklist"]] == ["결론 쓰기"]  # 원래 카드는 그대로
    assert "되돌렸습니다" in state["notice"]


@pytest.mark.parametrize("case", ["same", "trashed", "done", "missing"])
def test_merge_refuses_bad_targets(home, case):
    target, source = _pair()
    if case == "trashed":
        workbench.apply("trash", {"id": target})
    if case == "done":
        workbench.apply("complete", {"id": target})
    into = {"same": source, "missing": "없음"}.get(case, target)
    before = workbench.load()
    with pytest.raises(workbench.WorkbenchError):
        workbench.apply("merge", {"id": source, "into": into})
    assert workbench.load()["tasks"] == before["tasks"]  # 거절하면 아무것도 바뀌지 않는다


def test_merge_refuses_when_the_lists_would_overflow(home, monkeypatch):
    target, source = _pair()
    monkeypatch.setattr(workbench, "MAX_LIST", 2)
    with pytest.raises(workbench.WorkbenchError):
        workbench.apply("merge", {"id": source, "into": target})


# ---------------------------------------------------------------- [채택]
def test_adopt_clears_one_external_mark_and_check_does_not(home):
    tid = workbench.ai_create(title="외부 카드", done="한 일", todo="할 일 하나\n할 일 둘", blocked="막힘", external=True)["id"]
    workbench.apply("check_toggle", {"id": tid, "index": 0})
    assert _task(tid)["checklist"][0]["external"] is True  # 체크만으로는 풀리지 않는다
    workbench.apply("adopt", {"id": tid, "kind": "checklist", "index": 1})
    workbench.apply("adopt", {"id": tid, "kind": "log", "index": 0})
    t = _task(tid)
    assert [c["external"] for c in t["checklist"]] == [True, False]
    assert t["log"][0]["external_text"] is False and t["blocked"][0]["external_text"] is True
    brief = workbench.brief(t)
    assert f"{workbench.EXTERNAL_MARK} 할 일 둘" not in brief and "할 일 둘" in brief
    assert f"{workbench.EXTERNAL_MARK} 막힘" in brief
    for bad in ({"kind": "notes", "index": 0}, {"kind": "checklist", "index": 9}, {"kind": "log", "index": True}):
        with pytest.raises(workbench.WorkbenchError):
            workbench.apply("adopt", {"id": tid, **bad})


def test_adopt_all_clears_the_card_and_every_line_including_old_ai_notes(home):
    tid = workbench.ai_create(title="외부 카드", done="한 일", todo="할 일", blocked="막힘", external=True)["id"]
    data = workbench.load()
    data["tasks"][0]["ai_notes"] = [{"at": 1.0, "by": "ai", "text": "옛 메모", "external_text": True}]
    workbench.save(data)
    workbench.apply("adopt_all", {"id": tid})
    t = _task(tid)
    assert t["external_text"] is False
    assert not t["checklist"][0]["external"] and not t["log"][0]["external_text"]
    assert not t["blocked"][0]["external_text"] and not t["ai_notes"][0]["external_text"]
    assert workbench.EXTERNAL_MARK not in workbench.brief(t)


# ---------------------------------------------------------------- [이어서 작업]
@pytest.fixture
def rig(home):
    from ohbuba.gateway.web.run import workbench_api

    r = __import__("test_web").Rig()
    r.login()

    class Kernel:
        conversation_id = "conv-1"
        _session_log = None
        busy = False
        started = 0

        def is_busy(self):
            return self.busy

        def new_conversation(self):
            Kernel.started += 1
            self.conversation_id = f"conv-new-{Kernel.started}"
            return self.conversation_id

    r.kernel = Kernel()
    r.adapter.workbench_fn = lambda op, data: workbench_api(r.kernel, None, op, data)
    sent = []
    r.adapter.post_message = lambda *a, **k: sent.append(a) or "run"
    r.sent = sent
    yield r
    r.close()


def _csrf(r):
    return json.loads(r.req("GET", "/api/connections")[1])["csrf"]


def test_continue_opens_a_new_conversation_linked_to_the_card_and_sends_nothing(rig):
    csrf = _csrf(rig)
    tid = workbench.ai_create(title="이어갈 카드", todo="다음 일")["id"]
    resp, raw = rig.req("POST", "/api/workbench", {"op": "continue", "id": tid, "csrf": csrf})
    out = json.loads(raw)
    assert resp.status == 200 and out["current"] == tid
    assert out["conversation_id"] == "conv-new-1"
    assert _task(tid)["links"]["conversations"] == [{"value": "conv-new-1"}]
    assert "이어갈 카드" in out["notice"]
    assert rig.sent == []  # 모델에게 보낸 말이 없다(자동 시작 없음)
    tail = workbench.current_brief("conv-new-1")
    assert "이어갈 카드" in tail and "다음 일" in tail  # 카드는 꼬리에 자료로만 실린다


def test_continue_refuses_busy_done_and_unknown_cards_and_needs_csrf(rig):
    csrf = _csrf(rig)
    tid = workbench.ai_create(title="카드")["id"]
    body = {"op": "continue", "id": tid}
    assert rig.req("POST", "/api/workbench", body, cookie=None)[0].status == 401
    assert rig.req("POST", "/api/workbench", {**body, "csrf": csrf}, origin="http://evil.example")[0].status == 403
    assert rig.req("POST", "/api/workbench", body)[0].status == 403
    rig.kernel.busy = True
    assert rig.req("POST", "/api/workbench", {**body, "csrf": csrf})[0].status == 409
    rig.kernel.busy = False
    workbench.apply("complete", {"id": tid})
    assert rig.req("POST", "/api/workbench", {**body, "csrf": csrf})[0].status == 400
    assert rig.req("POST", "/api/workbench", {"op": "continue", "id": "없음", "csrf": csrf})[0].status == 400
    assert rig.kernel.started == 0 and rig.kernel.conversation_id == "conv-1"  # 거절하면 새 대화도 없다


def test_merge_and_adopt_need_cookie_origin_and_csrf(rig):
    csrf = _csrf(rig)
    target, source = _pair()
    for body in ({"op": "merge", "id": source, "into": target}, {"op": "adopt", "id": source, "kind": "log", "index": 0},
                 {"op": "adopt_all", "id": source}):
        assert rig.req("POST", "/api/workbench", body, cookie=None)[0].status == 401
        assert rig.req("POST", "/api/workbench", {**body, "csrf": csrf}, origin="http://evil.example")[0].status == 403
        assert rig.req("POST", "/api/workbench", body)[0].status == 403
    assert _task(source)["trashed_at"] is None and _task(source)["log"][0]["external_text"] is True


# ---------------------------------------------------------------- 비슷한 카드(화면 계산)
def test_similar_card_chip_only_for_pasted_cards_with_a_real_match(home):
    near = workbench.ai_create(title="분기 보고서 정리", todo="표 고치기")["id"]
    workbench.ai_create(title="이사 준비", todo="상자 사기")
    pasted = workbench.ai_create(title="분기 보고서 초안", todo="표 고치기", external=True)["id"]
    lone = workbench.ai_create(title="여행 계획", todo="숙소 찾기", external=True)["id"]
    chat = workbench.ai_create(title="분기 보고서 검토", todo="표 보기")["id"]
    tasks = workbench.load()["tasks"]
    out = _node("const by = id => D.find(t => t.id === id);"
                f"return ['{pasted}', '{lone}', '{chat}'].map(id => (L.similarCard(D, by(id)) || {{}}).id || null);", tasks)
    assert out[0] in (near, chat)  # 붙여 넣기로 만든 카드: 제목 낱말이 겹치는 진행 중 카드
    assert out[1] is None  # 겹치는 낱말이 없으면 칩 없음
    assert out[2] is None  # 대화로 만든 카드에는 칩을 붙이지 않는다
    workbench.apply("trash", {"id": near})
    workbench.apply("trash", {"id": chat})
    tasks = workbench.load()["tasks"]
    assert _node(f"return L.similarCard(D, D.find(t => t.id === '{pasted}'));", tasks) is None  # 휴지통 카드는 후보가 아니다


def test_done_lines_point_at_their_rows_and_user_merges_are_not_announced():
    card = {"id": "a", "title": "카드", "status": "doing", "checklist": [],
            "log": [{"at": 3, "text": "둘째"}, {"at": 1, "text": "첫째"}],
            "ai_notes": [{"at": 2, "text": "옛 메모", "external_text": True}],
            "changes": [{"id": "m", "at": 10, "kind": "merge", "by": "user", "from_title": "옛 카드"},
                        {"id": "u", "at": 11, "kind": "update", "counts": {"done": 1}}]}
    out = _node("return {lines: L.doneLines(D).map(e => [e.text, e.kind, e.index]), fresh: L.newChanges([D], 0).map(c => c.change.id),"
                " text: L.changeText(D.changes[0], D.title)};", card)
    assert out["lines"] == [["첫째", "log", 1], ["옛 메모", "ai_notes", 0], ["둘째", "log", 0]]
    assert out["fresh"] == ["u"]  # 사용자가 한 합치기는 대화창에 알리지 않는다
    assert out["text"] == "카드를 합쳤어요: 옛 카드"


# ---------------------------------------------------------------- 화면 동작(가짜 DOM)
def _pasted_state(now: float) -> dict:
    state = _state(now)
    state["tasks"].append({
        "id": "p1", "title": "보고서 요약", "status": "todo", "source": "external", "external_text": True,
        "updated_at": now - 1, "trashed_at": None, "summary": "",
        "checklist": [{"id": "pi", "text": "표 확인", "state": "open", "by": "ai", "external": True}],
        "log": [{"id": "pl", "at": now - 2, "by": "ai", "text": "요약 읽음", "external_text": True}],
        "blocked": [], "links": {"conversations": [], "urls": [], "outputs": []},
        "changes": []})
    return state


def test_screen_offers_merge_adopt_and_continue_only_on_press():
    now = time.time()
    out = _screen(f"""
      S.state.tasks[3].changes.push({{id: 'pc', at: {now + 5}, kind: 'create', counts: {{todo: 1}}}});
      S.poll(); await S.tick();
      const r = {{notice: S.ids['chat'].children.map(c => c.textContent), posts0: S.posts.length}};
      S.byClass('wc-open').find(c => c.textContent.includes('보고서 요약')).fire('click');
      const d = S.ids['wc-detail'];
      r.similar = S.byClass('wc-similar', d).map(x => x.textContent);
      r.ext = S.byClass('wc-extnote', d).length;
      r.adopt = S.buttons('채택', d).length;
      S.buttons('채택', d)[0].fire('click'); await S.tick();
      r.adoptAll = S.buttons('모두 채택', S.ids['wc-detail']).length;
      S.buttons('이어서 작업하기', S.ids['wc-detail'])[0].fire('click'); await S.tick();
      S.buttons('합치기', S.ids['wc-detail'])[0].fire('click'); await S.tick();
      r.posts = S.posts.map(p => [p.op, p.id, p.kind || p.into || null, p.index === undefined ? null : p.index]);
      S.byClass('wc-open').find(c => c.textContent.includes('보고서 요약')).fire('click');
      S.buttons('그대로 두기', S.ids['wc-detail'])[0].fire('click');
      r.dismissed = JSON.parse(S.store['ohbuba.workcard']).dismissed;
      r.similarAfter = S.byClass('wc-similar', S.ids['wc-detail']).length;
      return r;""", _pasted_state(now))
    assert out["posts0"] == 0  # 화면을 여는 것만으로는 아무것도 보내지 않는다(자동 시작 없음)
    assert any("작업카드를 만들었어요: 보고서 요약" in n and "비슷한 카드: 보고서" in n for n in out["notice"])
    assert out["similar"] and "보고서" in out["similar"][0]
    assert out["ext"] == 0 and out["adoptAll"] == 0  # 위쪽 "외부 글" 띠와 [모두 채택]은 없다
    assert out["adopt"] == 2  # 외부 할 일 한 줄과 한 일 한 줄에 [채택]
    assert out["posts"] == [["adopt", "p1", "checklist", 0],
                            ["continue", "p1", None, None], ["merge", "p1", "t1", None]]
    assert out["dismissed"] == ["p1"] and out["similarAfter"] == 0
