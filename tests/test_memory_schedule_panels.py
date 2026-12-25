"""기억·예약작업 화면(연결된 도구 화면과 같은 모양): 칩 걸러 보기, 검색, 자세히 보기, 수정·삭제는 자세히 보기에서만.
화면 스크립트(static/panelview.js)를 node의 가짜 DOM에서 그대로 돌린다. 서버·모델·실제 홈은 쓰지 않는다."""

from __future__ import annotations

import json

from test_2f5_ui_polish import EVIL, STATIC_DIR, run_ui

PRE = r"""
const cls = function (e, c) { return (" " + e.className + " ").indexOf(" " + c + " ") >= 0; };
const q = function (box, c) { return walk(box, []).filter(function (e) { return cls(e, c); }); };
const names = function (list) { return list.map(function (e) { return e.textContent; }); };
// btns: 줄 단추(small)만. 줄 전체를 누르는 단추와 닫기는 뺀다
const btns = function (e) { return walk(e, []).filter(function (x) { return x.tagName === "BUTTON" && cls(x, "small"); }).map(function (x) { return x.textContent; }); };
function mount(kind, data, handlers) {
  const box = document.createElement("div"), input = document.createElement("input");
  const cfg = kind === "mem"
    ? { box: box, input: input, chipsLabel: "종류", empty: "저장된 기억이 없습니다.", noMatch: "찾는 기억이 없습니다.",
        chips: [["확인됨", "확인됨", "on"], ["관찰, 미확인", "관찰, 미확인", "warn"]],
        groups: [["user", "사용자 기억", "blue", "book"], ["project", "프로젝트 기억", "teal", "folder"]] }
    : { box: box, input: input, chipsLabel: "상태", empty: "예약이 없습니다.", noMatch: "찾는 예약이 없습니다.",
        chips: [["on", "켜짐", "on"], ["off", "꺼짐", "off"], ["warn", "주의", "warn"]],
        groups: [["warn", "확인이 필요한 예약", "coral", "alert"], ["on", "켜진 예약", "teal", "clock"], ["off", "꺼진 예약", "gray", "pause"]] };
  const view = OhbubaPanel.create(cfg);
  view.set(kind === "mem" ? OhbubaPanel.memoryItems(data, handlers) : OhbubaPanel.scheduleItems(data, handlers));
  return { box: box, input: input, view: view };
}
function type(m, text) { m.input.value = text; m.input.oninput({}); }
const chip = function (m, name) { return q(m.box, "tv-chip").filter(function (e) { return e.textContent.indexOf(name) === 0; })[0]; };
const rows = function (m) { return q(m.box, "tv-li"); };
"""

MEM = {"editable": True, "items": [
    {"id": "m-0a1b2c", "kind": "확인됨", "ts": "2026-12-20T09:00", "scope": "user", "text": "답변은 존댓말로 짧게 해 달라고 했다"},
    {"id": "m-1d2e3f", "kind": "확인됨", "ts": "2026-12-18T09:00", "scope": "user", "text": EVIL},
    {"id": "m-4a5b6c", "kind": "관찰, 미확인", "ts": "2026-12-15T09:00", "scope": "user", "text": "아침에는 요약부터 읽는 편인 것 같다"},
    {"id": "m-7d8e9f", "kind": "확인됨", "ts": "2026-12-22T09:00", "scope": "project", "text": "이 프로젝트의 시험은 pytest로 돌린다"}]}


def sch(sid, name, **kw):
    base = {"id": sid, "name": name, "enabled": True, "schedule_text": "평일 09:00", "timezone": "Asia/Seoul", "next": "12-28 09:00",
            "last": {"icon": "✓", "label": "완료", "at": "12-25 09:00", "line": "요약 5건"}, "limits": {"max_minutes": 10, "max_cost_usd": 0.5, "max_steps": 30},
            "approval_scope": ["read"], "failures": 0, "limit_stops": 0}
    base.update(kw)
    return base


SCH = {"remote": False, "service": True, "never_note": "예약 실행에서는 쓸 수 없습니다", "items": [
    sch("s-news", "아침 뉴스 요약", unread=2),
    sch("s-disk", "디스크 여유 확인", schedule_text="2시간마다"),
    sch("s-month", "월말 정리", enabled=False, schedule_text="매주 금 18:00", next="", last=None),
    sch("s-repo", "주간 저장소 점검", failures=2, schedule_text="매주 월 10:00"),
    sch("s-file", "파일 정리", unverified="파일 수정 확인이 필요합니다")]}

H = """{ del: function (it) { calls.push(["del", it.id]); }, edit: function (it, ctx) { calls.push(["edit", it.id]); },
         run: function (it) { calls.push(["run", it.id]); }, toggle: function (it) { calls.push(["toggle", it.id]); },
         history: function (it) { calls.push(["history", it.id]); }, confirmFile: function (it) { calls.push(["file", it.id]); },
         remove: function (it) { calls.push(["remove", it.id]); } }"""


def run(code):
    return run_ui(PRE + "const calls = [];\n" + code, ("panelview.js",), with_fetch=True)


def test_memory_chips_filter_and_count_and_search_finds_text_date_and_id():
    value, html, fetched = run(f"""
      const m = mount("mem", {json.dumps(MEM, ensure_ascii=False)}, {H});
      const out = {{ groups: names(q(m.box, "tv-gname")), all: rows(m).length, counts: q(m.box, "tv-chip-count").map(function (e) {{ return e.textContent; }}) }};
      chip(m, "확인됨").click(); out.confirmed = rows(m).length; out.pressed = chip(m, "확인됨").getAttribute("aria-pressed");
      chip(m, "확인됨").click(); out.cleared = rows(m).length;                      // 한 번 더 누르면 풀린다
      type(m, "존댓말"); out.byText = rows(m).length;
      type(m, "2026-12-22"); out.byDate = rows(m).length;
      type(m, "m-4a5b"); out.byId = rows(m).length;
      type(m, "프로젝트"); out.byScope = rows(m).length;
      type(m, "없는말"); out.none = names(q(m.box, "tv-empty")); out.noneCounts = q(m.box, "tv-chip-count").map(function (e) {{ return e.textContent; }});
      type(m, ""); chip(m, "미확인") ? 0 : 0; chip(m, "관찰").click(); out.unconfirmed = rows(m).length;
      type(m, "요약"); out.both = rows(m).length; type(m, "존댓말"); out.bothNone = rows(m).length;
      done(out);
    """)
    assert html == [] and fetched == []  # 마크업으로 넣지 않고, 걸러 보기는 서버에 아무것도 보내지 않는다
    assert value["groups"] == ["사용자 기억", "프로젝트 기억"] and value["all"] == 4 and value["counts"] == ["3", "1"]
    assert value["confirmed"] == 3 and value["pressed"] == "true" and value["cleared"] == 4
    assert (value["byText"], value["byDate"], value["byId"], value["byScope"]) == (1, 1, 1, 1)
    assert value["none"] == ["찾는 기억이 없습니다."] and value["noneCounts"] == ["0", "0"]
    assert value["unconfirmed"] == 1 and value["both"] == 1 and value["bothNone"] == 0  # 검색과 칩은 함께 걸린다


def test_memory_detail_opens_shows_rows_and_keeps_delete_and_edit_and_literal_text():
    value, html, _ = run(f"""
      const m = mount("mem", {json.dumps(MEM, ensure_ascii=False)}, {H});
      const evil = rows(m).filter(function (e) {{ return e.textContent.indexOf("<script>") >= 0; }})[0];
      const rowButtons = btns(evil);
      q(evil, "tv-item")[0].click();
      const panel = q(m.box, "tv-detail")[0];
      const out = {{ rowButtons: rowButtons, panel: !!panel, dialog: panel.getAttribute("role"), dtitle: q(panel, "tv-dtitle")[0].textContent,
                    dl: names(walk(panel, []).filter(function (e) {{ return e.tagName === "DT" || e.tagName === "DD"; }})), buttons: btns(panel),
                    tags: walk(m.box, []).map(function (e) {{ return e.tagName; }}) }};
      m.box.onkeydown({{ key: "Escape", stopPropagation: function () {{ out.stopped = true; }} }});
      out.afterEsc = q(m.box, "tv-detail").length; out.openState = m.view.state.open;
      const view = mount("mem", {json.dumps({**MEM, "editable": False}, ensure_ascii=False)}, {H});
      out.readOnlyRow = btns(rows(view)[0]);
      done(out);
    """)
    assert html == []
    assert value["rowButtons"] == ["삭제", "수정"]  # 기억은 줄에 삭제·수정이 그대로 있다
    assert value["dtitle"] == EVIL and value["dl"][:2] == ["내용", EVIL] and "#m-1d2e3f" in value["dl"]  # 글자 그대로
    assert value["dl"][value["dl"].index("범위") + 1] == "사용자" and value["dialog"] == "dialog"
    assert value["buttons"] == ["삭제", "수정"]  # 자세히 보기에도 삭제·수정
    assert not any(t in ("A", "SCRIPT", "IMG") for t in value["tags"])
    assert value["stopped"] is True and value["afterEsc"] == 0 and value["openState"] == ""  # Esc는 자세히 보기만 닫는다
    assert value["readOnlyRow"] == ["삭제"]  # 원격(editable 아님)에서는 수정이 없다(기존과 같음)


def test_schedule_groups_chips_search_and_row_buttons_never_include_edit_or_delete():
    value, html, fetched = run(f"""
      const m = mount("sch", {json.dumps(SCH, ensure_ascii=False)}, {H});
      const out = {{ groups: names(q(m.box, "tv-gname")), counts: q(m.box, "tv-chip-count").map(function (e) {{ return e.textContent; }}) }};
      out.rowBtns = {{}}; rows(m).forEach(function (r) {{ out.rowBtns[q(r, "tv-name")[0].textContent] = btns(r).filter(function (t) {{ return t; }}); }});
      out.rowText = {{}}; rows(m).forEach(function (r) {{ out.rowText[q(r, "tv-name")[0].textContent] = r.textContent; }});
      chip(m, "주의").click(); out.warnOnly = rows(m).length; chip(m, "주의").click();
      chip(m, "꺼짐").click(); out.offOnly = names(q(m.box, "tv-name")); chip(m, "꺼짐").click();
      type(m, "2시간"); out.bySchedule = names(q(m.box, "tv-name")); type(m, "뉴스 평일"); out.byBoth = names(q(m.box, "tv-name"));
      type(m, "없는말"); out.none = names(q(m.box, "tv-empty")); type(m, "");
      done(out);
    """)
    assert html == [] and fetched == []
    assert value["groups"] == ["확인이 필요한 예약", "켜진 예약", "꺼진 예약"] and value["counts"] == ["2", "1", "2"]
    b = value["rowBtns"]
    assert b["아침 뉴스 요약"] == ["지금 실행", "끄기", "기록"] and b["월말 정리"] == ["지금 실행", "켜기", "기록"]
    assert b["파일 정리"] == ["지금 실행", "끄기", "파일 확인", "기록"]  # 파일 확인은 필요할 때만 줄에 나온다
    assert all("수정" not in v and "삭제" not in v for v in b.values())  # 수정·삭제는 줄에 없다
    assert "읽지 않은 결과 2" in value["rowText"]["아침 뉴스 요약"] and "요약 5건" not in value["rowText"]["아침 뉴스 요약"]  # 마지막 결과는 줄에 없다
    assert value["warnOnly"] == 2 and value["offOnly"] == ["월말 정리"]
    assert value["bySchedule"] == ["디스크 여유 확인"] and value["byBoth"] == ["아침 뉴스 요약"] and value["none"] == ["찾는 예약이 없습니다."]


def test_schedule_edit_and_delete_exist_only_in_the_detail_and_call_the_old_handlers():
    value, html, _ = run(f"""
      const m = mount("sch", {json.dumps(SCH, ensure_ascii=False)}, {H});
      const row = rows(m).filter(function (r) {{ return q(r, "tv-name")[0].textContent === "아침 뉴스 요약"; }})[0];
      const before = names(walk(m.box, []).filter(function (e) {{ return e.tagName === "BUTTON"; }})).filter(function (t) {{ return t === "수정" || t === "삭제"; }});
      q(row, "tv-item")[0].click();
      const panel = q(m.box, "tv-detail")[0];
      const pbtn = function (t) {{ return walk(panel, []).filter(function (e) {{ return e.tagName === "BUTTON" && e.textContent === t; }})[0]; }};
      const out = {{ before: before, detail: btns(panel).filter(function (t) {{ return t; }}),
                    dl: names(walk(panel, []).filter(function (e) {{ return e.tagName === "DT" || e.tagName === "DD"; }})) }};
      ["지금 실행", "끄기", "수정", "기록", "삭제"].forEach(function (t) {{ pbtn(t).click(); }});
      out.calls = calls;
      done(out);
    """)
    assert html == []
    assert value["before"] == []  # 자세히 보기를 열기 전에는 화면 어디에도 수정·삭제 단추가 없다
    assert value["detail"] == ["지금 실행", "끄기", "수정", "기록", "삭제"]
    assert value["calls"] == [["run", "s-news"], ["toggle", "s-news"], ["edit", "s-news"], ["history", "s-news"], ["remove", "s-news"]]
    dl = value["dl"]
    assert dl[dl.index("마지막 결과") + 1] == "✓ 완료 · 12-25 09:00 · 요약 5건"  # 마지막 결과는 자세히 보기에서 본다
    assert dl[dl.index("일정") + 1] == "평일 09:00 · Asia/Seoul" and "상한" in dl and "범위" in dl


def test_schedule_remote_detail_has_no_edit_delete_or_resume_and_error_rows_keep_history_only():
    data = {**SCH, "remote": True, "items": [sch("s-off", "꺼진 것", enabled=False), sch("s-bad", "깨진 것", error="일정을 읽지 못했습니다")]}
    value, _, _ = run(f"""
      const m = mount("sch", {json.dumps(data, ensure_ascii=False)}, {H});
      const out = {{}};
      rows(m).forEach(function (r) {{
        const name = q(r, "tv-name")[0].textContent; q(r, "tv-item")[0].click();
        out[name] = btns(q(m.box, "tv-detail")[0]).filter(function (t) {{ return t; }}); q(m.box, "tv-dclose")[0].click();
      }});
      done(out);
    """)
    assert value["꺼진 것"] == ["지금 실행", "기록"]  # 다른 기기에서는 켜기·수정·삭제가 없다(기존과 같음)
    assert value["깨진 것"] == ["기록"]


def test_attention_rule_matches_the_warnings_the_old_screen_showed():
    value, _, _ = run("""
      const need = OhbubaPanel.needsAttention;
      done([need({}), need({ error: "x" }), need({ failures: 1 }), need({ failures: 2 }), need({ limit_stops: 1 }), need({ unverified: "x" }),
            need({ nongit_edits: true }), need({ nongit_edits: true, nongit_edit_confirmed: true }),
            OhbubaPanel.warnings({ failures: 3, limit_stops: 2 }, {}), OhbubaPanel.warnings({ error: "깨짐", failures: 9 }, {})]);
    """)
    assert value[:8] == [False, True, False, True, True, True, True, False]
    assert value[8] == ["연속 실패 3회", "연속 한도 중지 2회(자동으로 끄지 않음)"] and value[9] == ["깨짐"]


def test_screen_wiring_keeps_old_features_and_confirmation_and_search_text_matches_other_text():
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
    assert html.index('src="/ui.js"') < html.index('src="/panelview.js"') < html.index('src="/app.js"')
    for keep in ('id="mem-mode"', 'id="mem-undo"', 'id="sch-new"', 'id="sch-refresh"', 'id="sch-form"', 'id="sh-list"'):
        assert keep in html, keep  # 저장 방식, 되돌리기, 새 예약, 새로 고침, 입력 폼, 실행 기록은 그대로
    remove = app[app.index("remove: function (it)"):]
    remove = remove[:remove.index("\n    }));")]
    assert remove.index("window.confirm(") < remove.index('op: "delete"')  # 지우기 전 기존 확인을 거친다
    assert "예약 '\" + it.name + \"'을(를) 지울까요? 실행 기록은 남습니다." in remove
    assert 'op: it.enabled ? "pause" : "resume"' in app and "openForm(it)" in app and 'confirmFile(it)' in app
    # 검색칸 안내 글자는 입력 글자와 같은 크기(상속). 11px로 줄이지 않는다
    rule = [ln for ln in css.splitlines() if ".tv.pnl .tv-input::placeholder" in ln]
    assert rule and "font-size:inherit" in rule[0] and "11px" not in rule[0]
    assert html.count('class="tv pnl"') == 2  # 두 화면 모두 연결된 도구 화면과 같은 검색칸 부품
    for ident in ('id="mem-q"', 'id="sch-search"'):
        assert 'class="tv-input"' in html[html.index(ident):html.index(">", html.index(ident))]
