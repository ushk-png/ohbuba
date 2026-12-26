"""작업카드 단계 2(Rev 2.57, 2F-34) 시험: 작업창 화면. 임시 HOME, 모델 호출 없음.

통과 기준 12(화면 시험), 13(글은 textContent로만, 쓰기 길은 토큰·Origin·CSRF), 14, 15, 16과
화면 계산 모듈(workcard_logic.js), 화면이 쓰는 작은 조작 4개(check_edit, check_confirm_all, blocked_add, blocked_delete),
색 대비 판정 함수(맞는 예시 통과·틀린 예시 적발).
화면 계산은 node로 돌린다(node가 없으면 그 시험만 건너뛴다). 실제 브라우저 화면은 사람이 확인한다.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from ohbuba import workbench

STATIC = Path(workbench.__file__).parent / "gateway" / "web" / "static"
LOGIC = STATIC / "workcard_logic.js"


@pytest.fixture
def home(tmp_path, monkeypatch):
    oh = tmp_path / "home" / ".ohbuba"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("OHBUBA_HOME", str(oh))
    return oh


def _text(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------- 화면 계산(node)
def _node(script: str, data) -> object:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node가 없어 화면 계산 시험을 건너뜁니다")
    code = ("const L = require(process.argv[1]);\n"
            "const D = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
            f"const out = (function(){{ {script} }})();\n"
            "process.stdout.write(JSON.stringify(out));")
    run = subprocess.run([node, "-e", code, str(LOGIC)], input=json.dumps(data), capture_output=True,
                         text=True, encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def _card(cid, status="doing", updated=0.0, items=(), next_step=None, blocked=(), trashed=None, **extra):
    return {"id": cid, "title": f"카드 {cid}", "status": status, "updated_at": updated, "trashed_at": trashed,
            "next_step": next_step, "checklist": [{"text": t, "state": s} for t, s in items],
            "blocked": [{"text": b, "at": 1} for b in blocked], "log": [], "changes": [], **extra}


def test_next_step_in_the_screen_matches_the_server_rule():
    cases = [
        _card("a", items=[("하나", "done"), ("둘", "open"), ("셋", "open")]),
        _card("b", items=[("하나", "open"), ("둘", "open")], next_step=1),
        _card("c", items=[("하나", "open"), ("둘", "done")], next_step=1),  # 지정한 항목이 끝났으면 첫 미완료
        _card("d", items=[("하나", "done")]),
        _card("e", items=[("하나", "suggested_done"), ("둘", "open")]),  # 완료로 보임은 아직 끝난 것이 아니다
        _card("f", items=[], next_step=3),
    ]
    js = _node("return D.map(L.nextIndex);", cases)
    assert js == [workbench.next_step_index(t) for t in cases] == [1, 1, 0, None, 0, None]


def test_now_list_takes_every_open_card_blocked_first_and_stops_at_seven():
    cards = [_card(f"c{i}", updated=float(i), items=[(f"일 {i}", "open")]) for i in range(9)]
    cards.append(_card("blk", updated=0.0, items=[("막힌 일", "open")], blocked=["답장 없음"]))
    cards.append(_card("fin", status="done", updated=99.0, items=[("끝", "open")]))
    cards.append(_card("bin", updated=98.0, items=[("휴지통", "open")], trashed=5.0))
    cards.append(_card("none", updated=97.0, items=[("다 함", "done")]))
    out = _node("return L.nowList(D);", cards)
    assert len(out) == 7  # 상한 7줄
    assert out[0]["id"] == "blk"  # 막힌 카드가 먼저
    assert [o["id"] for o in out[1:]] == ["c8", "c7", "c6", "c5", "c4", "c3"]  # 그다음 최근 갱신
    assert not {"fin", "bin", "none"} & {o["id"] for o in out}  # 완료·휴지통·할 일 없는 카드는 빠진다


def test_list_filter_hides_done_by_default_and_shows_it_under_the_done_chip():
    cards = [_card("a", status="doing", updated=1.0), _card("b", status="done", updated=2.0),
             _card("c", status="waiting", updated=0.5), _card("d", status="todo", updated=3.0, trashed=1.0)]
    out = _node("return [L.filterCards(D, {}), L.filterCards(D, {status: 'done'}), L.filterCards(D, {status: 'waiting'}),"
                " L.filterCards(D, {trash: true}), L.filterCards(D, {query: '카드 A'})].map(x => x.map(t => t.id));",
                cards)
    assert out == [["c", "a"], ["b"], ["c"], ["d"], ["a"]]  # 기다림이 진행 중보다 먼저, 검색은 대소문자 무시


def test_today_briefing_has_yesterday_today_and_blocked():
    now = 1_800_000_000  # 고정 시각. 어제·오늘 경계는 node의 지역 시간으로 계산한다
    card = _card("a", items=[("오늘 할 일", "open")], blocked=["회신 대기"])
    card["log"] = [{"at": now - 86400, "by": "ai", "text": "어제 한 일"},
                   {"at": now - 86400 * 5, "by": "ai", "text": "오래전 일"}]
    card["ai_notes"] = [{"at": now - 86400, "text": "옛 AI 메모", "external_text": True}]
    out = _node(f"return L.todayBriefing(D, {now});", [card])
    assert [y["text"] for y in out["yesterday"]] == ["어제 한 일", "옛 AI 메모"]
    assert out["yesterday"][1]["external"] is True  # 2단계 AI 메모의 외부 표시를 지킨다
    assert [t["text"] for t in out["today"]] == ["오늘 할 일"]
    assert [b["text"] for b in out["blocked"]] == ["회신 대기"]


def test_split_lines_linked_card_and_change_notices():
    cards = [_card("a", updated=1.0, links={"conversations": [{"value": "conv-1"}]},
                   changes=[{"id": "x1", "at": 10.0, "kind": "create", "counts": {}}]),
             _card("b", updated=2.0, links={"conversations": [{"value": "conv-1"}]},
                   changes=[{"id": "x2", "at": 20.0, "kind": "update", "counts": {"done": 2, "todo": 1}},
                            {"id": "x3", "at": 30.0, "kind": "update", "counts": {"todo": 1}, "undone_at": 31.0}]),
             _card("c", updated=3.0, links={"conversations": [{"value": "conv-2"}]}, status="done")]
    out = _node("return {split: L.splitLines('- 하나\\n\\n• 둘\\r\\n  셋  '), linked: (L.linkedCard(D, 'conv-1') || {}).id,"
                " none: L.linkedCard(D, 'conv-2'), fresh: L.newChanges(D, 15).map(c => c.text),"
                " all: L.newChanges(D, 0).map(c => c.change.id), latest: L.latestChangeAt(D)};", cards)
    assert out["split"] == ["하나", "둘", "셋"]
    assert out["linked"] == "b"  # 같은 대화에 둘이면 최근 갱신한 카드
    assert out["none"] is None  # 완료한 카드는 카드 바에 걸지 않는다
    assert out["fresh"] == ["카드 갱신: 한 일 2, 할 일 1"]  # 본 뒤의 변경만, 되돌린 묶음은 빼고
    assert out["all"] == ["x1", "x2"] and out["latest"] == 30.0


# ---------------------------------------------------------------- 화면이 쓰는 작은 조작
def test_user_edit_of_an_item_clears_the_external_mark_and_survives_undo(home):
    res = workbench.ai_create(title="카드", todo="외부 할 일", external=True)
    tid = res["id"]
    upd = workbench.ai_update(task_id=tid, todo="AI가 더한 일")
    workbench.apply("check_edit", {"id": tid, "index": 1, "text": "내가 고친 일"})
    workbench.apply("check_edit", {"id": tid, "index": 0, "text": "내가 고친 외부 일"})
    items = workbench.load()["tasks"][0]["checklist"]
    assert [(c["text"], c["external"], c["by"]) for c in items] == [("내가 고친 외부 일", False, "user"),
                                                                       ("내가 고친 일", False, "user")]
    state = workbench.apply("undo", {"id": tid, "change_id": upd["change_id"]})
    assert [c["text"] for c in state["tasks"][0]["checklist"]] == ["내가 고친 외부 일", "내가 고친 일"]
    assert "고친 할 일 '내가 고친 일'" in state["notice"]
    with pytest.raises(workbench.WorkbenchError):
        workbench.apply("check_edit", {"id": tid, "index": 0, "text": "  "})
    with pytest.raises(workbench.WorkbenchError):
        workbench.apply("check_edit", {"id": tid, "index": 9, "text": "없는 번호"})


def test_undo_still_removes_ai_items_the_user_did_not_touch(home):
    tid = workbench.ai_create(title="카드", todo="원래")["id"]
    upd = workbench.ai_update(task_id=tid, todo="AI 추가")
    state = workbench.apply("undo", {"id": tid, "change_id": upd["change_id"]})
    assert [c["text"] for c in state["tasks"][0]["checklist"]] == ["원래"]


def test_confirm_all_checks_only_ai_suggested_items(home):
    tid = workbench.ai_create(title="카드", todo="가\n나\n다")["id"]
    workbench.ai_update(task_id=tid, suggest=[0, 2], reason="끝난 듯")
    task = workbench.apply("check_confirm_all", {"id": tid})["tasks"][0]
    assert [c["state"] for c in task["checklist"]] == ["done", "open", "done"]
    assert task["checklist"][0]["checked_at"] and task["checklist"][1]["checked_at"] is None
    assert task["checklist"][0]["reason"] == "" and task["checklist"][0]["checked"] is True
    assert task["status"] != "done"  # 완료 처리는 여전히 사용자의 [완료] 버튼만


def test_blocked_add_and_delete_are_the_users(home):
    tid = workbench.apply("create", {"title": "카드"})["tasks"][0]["id"]
    task = workbench.apply("blocked_add", {"id": tid, "text": "답장 기다림"})["tasks"][0]
    assert [(b["text"], b["by"]) for b in task["blocked"]] == [("답장 기다림", "user")]
    assert workbench.apply("blocked_delete", {"id": tid, "index": 0})["tasks"][0]["blocked"] == []
    with pytest.raises(workbench.WorkbenchError):
        workbench.apply("blocked_add", {"id": tid, "text": ""})
    with pytest.raises(workbench.WorkbenchError):
        workbench.apply("blocked_delete", {"id": tid, "index": 0})


@pytest.fixture
def rig(home):
    from ohbuba.gateway.web.run import workbench_api

    r = __import__("test_web").Rig()
    r.login()

    class Kernel:
        conversation_id = "conv-1"
        _session_log = None

        def is_busy(self):
            return False

    r.adapter.workbench_fn = lambda op, data: workbench_api(Kernel(), None, op, data)
    yield r
    r.close()


def _csrf(r):
    return json.loads(r.req("GET", "/api/connections")[1])["csrf"]


def test_new_screen_ops_need_cookie_origin_and_csrf(rig):
    csrf = _csrf(rig)
    tid = json.loads(rig.req("POST", "/api/workbench", {"op": "create", "title": "가", "csrf": csrf})[1])["tasks"][0]["id"]
    for op, extra in (("blocked_add", {"text": "몰래"}), ("check_confirm_all", {}),
                      ("check_edit", {"index": 0, "text": "몰래"}), ("blocked_delete", {"index": 0})):
        body = {"op": op, "id": tid, **extra}
        assert rig.req("POST", "/api/workbench", body, cookie=None)[0].status == 401
        assert rig.req("POST", "/api/workbench", {**body, "csrf": csrf}, origin="http://evil.example")[0].status == 403
        assert rig.req("POST", "/api/workbench", body)[0].status == 403
    assert workbench.load()["tasks"][0]["blocked"] == []
    resp, raw = rig.req("POST", "/api/workbench", {"op": "blocked_add", "id": tid, "text": "진짜", "csrf": csrf})
    assert resp.status == 200 and json.loads(raw)["tasks"][0]["blocked"][0]["text"] == "진짜"


def test_logic_script_is_served_and_loaded_before_the_panel_script(rig):
    resp, raw = rig.req("GET", "/workcard_logic.js")
    assert resp.status == 200 and resp.getheader("Content-Type", "").startswith("text/javascript")
    assert raw == (STATIC / "workcard_logic.js").read_bytes()  # 바이트로 비교(Windows 체크아웃은 줄 끝이 CRLF)
    html = _text("index.html")
    assert html.index('src="/workcard_logic.js"') < html.index('src="/workbench.js"')


# ---------------------------------------------------------------- 화면 정적 검사
def test_screen_draws_text_only_and_never_parses_html():
    for name in ("workbench.js", "workcard_logic.js"):
        src = _text(name)
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            assert bad not in src, f"{name}: {bad}"
    js = _text("workbench.js")
    assert "textContent" in js
    assert "csrf" in js and "/api/workbench" in js  # 모든 쓰기는 같은 길(쿠키·Origin·CSRF 확인)로


def test_panel_parts_are_in_the_page():
    html = _text("index.html")
    for hook in ('id="workbench"', 'id="wc-strip"', 'id="wc-count"', 'id="wc-expand"', 'id="wc-collapse"',
                 'id="wc-brief"', 'id="wc-summary"', 'id="wc-find"', 'id="wc-more"', 'id="wc-filter"', 'id="wc-q"', 'id="wc-grid"', 'id="wc-detail"',
                 'id="wc-bar"', 'id="wc-cmd"', 'id="wc-toast"', 'id="wc-drafts"', 'id="wc-empty"', 'id="wc-skeleton"'):
        assert hook in html, hook
    assert 'aria-controls="wc-body"' in html and 'role="dialog"' in html
    js = _text("workbench.js")
    for word in ("지금 내가 볼 일", "오늘 브리핑", "다음 한 걸음", "수행한 작업 내역", "막힌 것", "AI가 바꾼 것", "AI 제안 모두 확정",
                 "되돌리기", "이전 초안"):
        assert word in js or word in html, word
    assert "localStorage" in js and "/api/workbench/ui" not in js  # 접힘·확대는 이 브라우저의 화면 설정에만
    assert 'e.key === "\\\\"' in js and '"k"' in js  # Ctrl/⌘+\ 토글, Ctrl/⌘+K 명령 입력창


def _block(css: str, selector: str) -> str:
    start = css.index(selector + "{") + len(selector) + 1
    return css[start:css.index("}", start)]


def _vars(block: str) -> dict[str, str]:
    return dict(re.findall(r"(--[\w-]+):\s*([^;}]+)", block))


def test_panel_size_collapse_sheet_touch_and_motion_rules():
    css = _text("app.css")
    assert "width:var(--wb-w,min(720px,60vw))" in css  # 기본은 그대로, 손잡이로 바꾼 폭(--wb-w)이 있으면 그 값
    assert ".stage{min-width:360px}" in css
    assert ".workbench.collapsed{" in css and ".workbench.sheet{" in css and ".workbench.expanded{" in css
    assert "min-height:44px" in css and "min-width:44px" in css
    reduced = css[css.index("@media (prefers-reduced-motion:reduce)"):]
    assert "animation:none" in reduced and "transition:none" in reduced
    part = css[css.index("작업창(작업카드 단계 2"):]
    assert "box-shadow:var(--wc-shadow)" in _block(css, ".wc-card,.wc-next") and "linear-gradient" not in part
    accent_rules = [m for m in re.findall(r"(\.wc-[\w.-]+)\{[^}]*background:var\(--accent\)", css)]
    assert accent_rules == [".wc-new-btn"]  # 강조색으로 채우는 버튼은 [새 작업]뿐
    main_btn = _block(css, ".workbench .wc-main-btn")  # 상세의 큰 버튼은 윤곽선형이고 누르는 곳은 44px
    assert "background:transparent" in main_btn and "border:1px solid var(--accent)" in main_btn and "min-height:44px" in main_btn


BANDS = {"blocked": "#D39A91", "doing": "#9AA5C8", "waiting": "#E6D096", "todo": "#E1DDD6", "done": "#93BFA7"}


def test_cards_are_white_with_a_left_band_of_the_fixed_color_per_status():
    css = _text("app.css")
    light = _vars(css[css.index(":root{--wc-doing"):].split("}", 1)[0])
    assert {k: light[f"--band-{k}"] for k in BANDS} == BANDS
    base = _block(css, ".wc-card,.wc-next")
    assert "background:var(--card)" in base and "border-left:4px solid var(--band)" in base
    for k in BANDS:
        assert f".st-{k}{{--band:var(--band-{k});" in css, k


# ---------------------------------------------------------------- 색 대비
def _lum(hexcolor: str) -> float:
    h = hexcolor.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    chans = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255
        chans.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * chans[0] + 0.7152 * chans[1] + 0.0722 * chans[2]


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def low_contrast(theme: dict[str, str], pairs, minimum: float = 4.5) -> list[str]:
    """글자색·바탕색 쌍 중 대비가 minimum보다 낮은 것을 돌려준다."""
    return [f"{fg}/{bg}={contrast(theme[fg], theme[bg]):.2f}" for fg, bg in pairs
            if contrast(theme[fg], theme[bg]) < minimum]


def test_contrast_checker_passes_good_and_flags_bad():
    assert round(contrast("#000", "#fff"), 1) == 21.0
    assert low_contrast({"--a": "#1d4ed8", "--b": "#ffffff"}, [("--a", "--b")]) == []
    assert low_contrast({"--a": "#9ab0ff", "--b": "#ffffff"}, [("--a", "--b")])  # 연한 파랑 글자는 흰 바탕에서 적발


STATES = ("doing", "blocked", "waiting", "todo", "done")


def _themes() -> dict[str, dict[str, str]]:
    css = _text("app.css")
    light = {**_vars(_block(css, ":root")), **_vars(css[css.index(":root{--wc-doing"):].split("}", 1)[0])}
    dark = {**_vars(_block(css, "body.theme-dark")), **_vars(css[css.index("body.theme-dark{--wc-doing"):].split("}", 1)[0])}
    system = css[css.index("@media (prefers-color-scheme:dark){body.theme-system{--wc-doing"):].split("}", 1)[0]
    return {"light": light, "dark": dark, "system-dark": {**dark, **_vars(system)}}


def test_state_colors_have_light_and_dark_pairs_and_enough_contrast():
    themes = _themes()
    for st in STATES:  # 상태색은 한 곳에서 밝은·어두운 값을 짝으로 갖는다
        for key in (f"--wc-{st}", f"--wc-{st}-bg"):
            assert key in themes["light"] and key in themes["dark"], key
            assert themes["dark"][key] == themes["system-dark"][key], key  # 시스템 어두운 모드도 같은 값
            assert themes["light"][key] != themes["dark"][key], key
    pairs = [(f"--wc-{st}", f"--wc-{st}-bg") for st in STATES]  # 상태 칩 글자
    pairs += [(f"--wc-{st}", bg) for st in STATES for bg in ("--card", "--bg")]  # 알약·버튼 글자
    pairs += [("--accent-fg", "--accent"), ("--accent", "--card"), ("--fg", "--card"), ("--muted", "--card"), ("--muted", "--side")]
    for name in ("light", "dark"):
        assert low_contrast(themes[name], pairs) == [], name


# ---------------------------------------------------------------- 작업창 코드를 가짜 DOM에서 실제로 돌리기
FAKE_DOM = Path(__file__).parent / "workcard_dom" / "fake_dom.js"


def _screen(scenario: str, state: dict, *, narrow: bool = False) -> dict:
    """workbench.js를 가짜 DOM에서 돌리고 scenario(비동기 JS 본문)가 돌려준 값을 받는다."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node가 없어 화면 동작 시험을 건너뜁니다")
    code = ("const {boot} = require(process.argv[1]);\n"
            "const state = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
            f"const S = boot(process.argv[2], {{state, narrow: {'true' if narrow else 'false'}}});\n"
            "process.on('unhandledRejection', e => { console.error(e && e.stack || e); process.exit(3); });\n"
            f"(async () => {{ await S.tick(); {scenario} }})()"
            ".then(out => process.stdout.write(JSON.stringify(out)), e => { console.error(e.stack); process.exit(2); });")
    run = subprocess.run([node, "-e", code, str(FAKE_DOM), str(STATIC)], input=json.dumps(state),
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def _state(now: float) -> dict:
    links = {"conversations": [{"value": "conv-1"}], "urls": [{"value": "https://example.com", "external_text": True}],
             "outputs": []}
    t1 = {"id": "t1", "title": "보고서", "topic": "일", "status": "doing", "source": "ohbuba", "summary": "목표 한 줄",
          "updated_at": now - 100, "trashed_at": None, "auto_record": True, "next_step": 1, "notes": "내 메모",
          "checklist": [{"id": "i1", "text": "자료 모으기", "state": "done", "by": "ai", "checked_at": now - 50},
                        {"id": "i2", "text": "<b>초안</b>", "state": "open", "by": "ai", "external": True},
                        {"id": "i3", "text": "검토", "state": "suggested_done", "by": "ai", "reason": "끝난 듯"}],
          "log": [{"id": "l1", "at": now - 86400, "by": "ai", "text": "어제 일"}],
          "blocked": [{"id": "b1", "at": now - 10, "by": "ai", "text": "회신 대기", "external_text": True}],
          "ai_notes": [{"at": now - 3600, "text": "옛 AI 메모", "external_text": True}],
          "links": links, "changes": [{"id": "x1", "at": now - 5, "kind": "update", "counts": {"todo": 1}}]}
    empty = {"conversations": [], "urls": [], "outputs": []}
    t2 = {"id": "t2", "title": "끝난 카드", "status": "done", "updated_at": now - 1000, "trashed_at": None,
          "checklist": [{"text": "끝", "state": "done"}], "log": [], "blocked": [], "links": empty, "changes": []}
    t3 = {"id": "t3", "title": "기다리는 카드", "status": "waiting", "waiting_for": "답장", "updated_at": now - 2000,
          "trashed_at": None, "checklist": [], "log": [], "blocked": [], "links": empty, "changes": []}
    return {"tasks": [t1, t2, t3], "current": None, "conversation_id": "conv-1",
            "drafts": [{"id": "d1", "kind": "create", "fields": {"title": "옛 초안"}, "external_text": True}]}


def test_panel_opens_from_the_strip_remembers_it_and_shows_the_lists():
    import time

    out = _screen("""
      const r = {count: S.ids['wc-count'].textContent, cards: S.byClass('wc-card').map(c => c.textContent),
                 summary: S.ids['wc-summary'].textContent, brief: S.ids['wc-brief'].textContent,
                 drafts: S.ids['wc-drafts'].textContent, bar: S.ids['wc-bar'].hidden ? null : S.ids['wc-bar'].textContent,
                 closed: S.ids['workbench'].className};
      S.ids['wc-strip'].fire('click'); r.opened = S.ids['workbench'].className; r.saved = S.store['ohbuba.workcard'];
      S.ids['wc-expand'].fire('click'); r.expanded = S.ids['workbench'].className;
      S.key('\\\\', {ctrlKey: true}); r.toggled = S.ids['workbench'].className;
      S.key('k', {metaKey: true}); r.palette = S.ids['wc-cmd'].hidden ? 0 : S.ids['wc-cmd-list'].children.length;
      S.key('Escape'); r.paletteClosed = S.ids['wc-cmd'].hidden;
      return r;""", _state(time.time()))
    assert "collapsed" in out["closed"].split()  # 처음에는 접힌 띠
    assert out["count"] == "1"  # 내가 볼 일 개수(막힌 카드)
    assert len(out["cards"]) == 2 and "끝난 카드" not in "".join(out["cards"])  # 완료 카드는 기본 목록에 없다
    assert "지금 내가 볼 일이 1건 있어요" in out["summary"]
    # 막힌 카드는 "막힘 · 이유" 한 줄만 보인다. 바깥 글에는 외부 표시가 붙는다
    assert "막힘 · 회신 대기" in "".join(out["cards"]) and "외부" in "".join(out["cards"])
    # 막히지 않은 진행 중 카드는 다음 한 걸음을 글 그대로 보인다(HTML 해석 없음)
    free = _state(time.time())
    free["tasks"][0]["blocked"] = []
    doing = _screen("return {cards: S.byClass('wc-card').map(c => c.textContent)};", free)
    line = "".join(doing["cards"])
    assert "<b>초안</b>" in line and "외부" in line
    assert "어제 일" in out["brief"] and "회신 대기" in out["brief"]
    assert "이전 초안" in out["drafts"] and "옛 초안" in out["drafts"]
    assert out["bar"] and "보고서" in out["bar"]  # 이 대화에 연결된 카드 바
    assert "collapsed" not in out["opened"] and json.loads(out["saved"]) == {"open": True, "expanded": False, "dismissed": []}
    assert "expanded" in out["expanded"] and "collapsed" in out["toggled"]
    assert out["palette"] >= 3 and out["paletteClosed"] is True


def test_detail_check_add_paste_and_next_step_go_to_the_server():
    import time

    free = _state(time.time())
    free["tasks"][0]["blocked"] = []  # 목록의 체크 버튼은 진행 중 카드에만 있다. 막힌 카드는 '내 확인 필요'로 간다
    out = _screen("""
      S.byClass('wc-open', S.byClass('g-doing')[0])[0].fire('click');
      const d = S.ids['wc-detail'], r = {text: d.textContent};
      S.byClass('wc-check', d)[2].fire('click');        // 완료로 보임 항목(3번째)을 사용자가 확정
      await S.tick();  // 가짜 서버는 바뀌지 않은 상태를 돌려주므로 [AI 제안 모두 확정]이 다시 보인다
      S.buttons('AI 제안 모두 확정', S.ids['wc-detail']).forEach(b => b.fire('click'));
      const add = S.byClass('wc-add', S.ids['wc-detail'])[0];
      add.value = '새 일'; add.fire('keydown', {key: 'Enter'});
      add.fire('paste', {clipboardData: {getData: () => '- 하나\\n\\n둘'}});
      await S.tick();
      S.byClass('wc-quick')[0].fire('click');          // 목록의 [다음 한 걸음 끝냄]
      await S.tick();
      r.posts = S.posts.map(p => [p.op, p.id || null, p.index === undefined ? null : p.index, p.text || null, p.csrf]);
      return r;""", free)
    for word in ("다음 한 걸음", "수행한 작업 내역", "옛 AI 메모", "막힘·기다림 적기", "AI가 바꾼 것", "되돌리기", "완료로 보임: 끝난 듯"):
        assert word in out["text"], word
    assert out["posts"] == [["check_toggle", "t1", 2, None, "csrf-1"],
                            ["check_confirm_all", "t1", None, None, "csrf-1"],
                            ["check_add", "t1", None, "새 일", "csrf-1"],
                            ["check_add", "t1", None, "하나", "csrf-1"],
                            ["check_add", "t1", None, "둘", "csrf-1"],
                            ["check_toggle", "t1", 1, None, "csrf-1"]]


def test_new_ai_changes_show_a_notice_in_the_chat_with_undo():
    import time

    now = time.time()
    out = _screen(f"""
      const r = {{before: S.ids['chat'].children.length}};
      S.state.tasks[0].changes.push({{id: 'x9', at: {now + 5}, kind: 'update', counts: {{done: 1, todo: 2}}}});
      S.poll(); await S.tick();
      r.after = S.ids['chat'].children.map(c => c.textContent);
      S.buttons('되돌리기', S.ids['chat'])[0].fire('click'); await S.tick();
      r.posts = S.posts.map(p => [p.op, p.id, p.change_id]);
      return r;""", _state(now))
    assert out["before"] == 0  # 처음 불러올 때 있던 변경은 알리지 않는다
    assert len(out["after"]) == 1 and "카드 갱신: 한 일 1, 할 일 2" in out["after"][0]
    assert out["posts"] == [["undo", "t1", "x9"]]


def test_phone_opens_the_panel_as_a_full_screen_sheet():
    import time

    out = _screen("""
      S.ids['wc-strip'].fire('click'); const r = {open: S.ids['workbench'].className};
      S.key('Escape'); r.closed = S.ids['workbench'].className; return r;""", _state(time.time()), narrow=True)
    assert "sheet" in out["open"].split() and "collapsed" not in out["open"].split()
    assert "collapsed" in out["closed"].split()
