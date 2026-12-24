"""연결된 도구 화면 정리(2F-47) 시험: 가짜 자료로 그룹, 검색, 필터, 기본 펼침, 위험 표시, 자세히 보기, 접근성을 본다."""

from __future__ import annotations

import json
import re
import time

from test_2f5_ui_polish import STATIC_DIR, run_ui

CSS = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
SRC = (STATIC_DIR / "toolsview.js").read_text(encoding="utf-8")

PRELUDE = """
const find = function (box, test) { return walk(box, []).filter(test); };
const cls = function (re) { return function (e) { return re.test(e.className); }; };
const input = function (box) { return find(box, function (e) { return e.tagName === "INPUT"; })[0]; };
const type = function (box, q) { const i = input(box); i.value = q; i.oninput({}); };
const rows = function (box) { return find(box, cls(/(^| )tv-item( |$)/)); };
const heads = function (box) { return find(box, cls(/(^| )tv-ghead( |$)/)); };
const resultText = function (box) { return find(box, cls(/tv-result-text/))[0]._text; };
const headInfo = function (box) { return heads(box).map(function (h) { return { text: h.textContent, open: h.getAttribute("aria-expanded") }; }); };
"""


def tool(name, desc="설명", access="읽기 전용", risk="읽기"):
    return {"name": name, "description": desc, "access": access, "risk": risk}


def data(builtin_groups, tools=(), skills=(), apps=None):
    out = {"builtin": {"count": sum(len(g[1]) for g in builtin_groups),
                       "groups": [{"kind": k, "tools": t} for k, t in builtin_groups]},
           "tools": {"count": len(tools), "enabled": True, "items": list(tools)},
           "skills": {"count": len(skills), "enabled": True, "items": list(skills)}}
    if apps is not None:
        out["apps"] = apps
    return out


def ui(payload, body):
    value, html, fetched = run_ui(PRELUDE + f"const box = document.createElement('div'); OhbubaTools.render(box, {json.dumps(payload, ensure_ascii=False)});\n" + body,
                                  ("toolsview.js",), with_fetch=True)
    assert html == [] and fetched == []  # 마크업으로 넣지 않고 서버로 아무것도 보내지 않는다
    return value


BIG = data(
    [("파일", [tool(f"files_{i}") for i in range(6)]), ("셸", [tool("shell_run", risk="서버·시스템 명령"), tool("shell_b", risk="되돌릴 수 있음")]),
     ("웹", [tool("web_get", risk="외부 전송"), tool("web_b", risk="외부 전송"), tool("web_c")]),
     ("기타", [tool("workbench_find"), tool("workbench_create", risk="되돌릴 수 있음"), tool("mystery_tool", risk="")])],
    tools=[{"name": f"ut{i}", "state": "사용 중", "description": "내 도구", "risk": "낮음"} for i in range(5)]
    + [{"name": "ut_bad", "state": "승인 내용과 다름", "mismatch": True, "description": "바뀜", "risk": "높음"},
       {"name": "ut_off", "state": "꺼짐", "description": "꺼 둠"}],
    skills=[{"name": f"sk{i}", "state": "사용 중", "origin": "직접 만듦", "description": "스킬 설명"} for i in range(4)]
    + [{"name": "imp", "state": "꺼짐", "origin": "가져옴", "description": "가져온 스킬"}])


def test_summary_counts_match_the_data_and_groups_hold_their_items():
    v = ui(BIG, """
      const kinds = find(box, cls(/tv-kind-count/)).map(function (e) { return e._text; });
      done({ kinds: kinds, result: resultText(box), heads: headInfo(box).map(function (h) { return h.text; }) });
    """)
    builtin = 6 + 2 + 3 + 3
    tools = builtin + 7
    assert v["kinds"] == [str(tools + 5), str(tools), "5"]  # 전체, 도구, 스킬
    assert v["result"] == f"{tools + 5}개 표시 중"
    assert "파일6개" in v["heads"][0] and "셸2개" in v["heads"][1] and "웹3개" in v["heads"][2]
    assert any(h.startswith("작업카드2개") for h in v["heads"])  # workbench_ 이름은 작업카드로
    assert any(h.startswith("기타1개") for h in v["heads"])  # 대응표에 없는 이름은 기타(오류 없음)
    assert any(h.startswith("가져옴1개") for h in v["heads"]) and any(h.startswith("직접 만듦4개") for h in v["heads"])


def test_default_open_rule_warn_open_two_or_three_open_one_or_four_plus_closed():
    v = ui(BIG, "done(headInfo(box));")
    by = {h["text"].split("개")[0].rstrip("0123456789"): h for h in v}
    state = {re.sub(r"\d+개$", "", h["text"]): h["open"] for h in v}
    assert state["파일"] == "false"  # 6개: 접힘
    assert state["셸"] == "true" and state["웹"] == "true"  # 2~3개: 펼침
    assert state["작업카드"] == "true"  # 2개
    assert state["기타"] == "false"  # 1개: 접힘
    assert state["사용자 도구"] == "true"  # 7개이지만 주의(승인과 다름)가 있어 펼침
    assert state["직접 만듦"] == "false" and state["가져옴"] == "false"
    assert by  # 헤더가 만들어짐


def test_search_filters_by_name_and_description_updates_counts_and_shows_empty_message():
    v = ui(BIG, """
      type(box, "내 도구");
      const after = { result: resultText(box), rows: rows(box).length, heads: headInfo(box) };
      type(box, "zzzz없는말");
      const none = { text: box.textContent, rows: rows(box).length, result: resultText(box) };
      type(box, "FILES_3");
      done({ after: after, none: none, ci: rows(box).length });
    """)
    assert v["after"]["result"] == "5개 표시 중" and v["after"]["rows"] == 5  # 이름이 아니라 설명으로 걸림
    assert len(v["after"]["heads"]) == 1 and v["after"]["heads"][0]["open"] == "true"  # 걸러지면 펼침, 그룹 개수도 바뀜
    assert "일치하는 항목이 없습니다." in v["none"]["text"] and v["none"]["rows"] == 0 and v["none"]["result"] == "0개 표시 중"
    assert v["ci"] == 1  # 대소문자 무시


def test_status_chips_filter_toggle_and_combine_with_kind():
    v = ui(BIG, """
      const chips = find(box, cls(/(^| )tv-chip( |$)/));
      const counts = chips.map(function (c) { return c.children[2]._text; });
      chips[2].click();
      const warn = { rows: rows(box).length, pressed: chips[2].getAttribute("aria-pressed"), reset: find(box, cls(/tv-reset/))[0].hidden };
      chips[2].click();
      const back = { rows: rows(box).length, pressed: chips[2].getAttribute("aria-pressed"), reset: find(box, cls(/tv-reset/))[0].hidden };
      const kinds = find(box, cls(/(^| )tv-kind( |$)/));
      kinds[2].click(); chips[1].click();
      const skillOff = { rows: rows(box).length, text: rows(box)[0].textContent, counts: find(box, cls(/(^| )tv-chip( |$)/)).map(function (c) { return c.children[2]._text; }) };
      find(box, cls(/tv-reset/))[0].onclick({});
      done({ counts: counts, warn: warn, back: back, skillOff: skillOff, after: resultText(box) });
    """)
    assert v["counts"] == ["23", "2", "1"]  # 켜짐, 꺼짐, 주의(종류와 검색에 맞는 전체 기준)
    assert v["warn"] == {"rows": 1, "pressed": "true", "reset": False}  # 주의 1개(승인과 다른 도구)
    assert v["back"] == {"rows": 14, "pressed": "false", "reset": True}  # 한 번 더 누르면 풀리고 기본 펼침 상태로 돌아간다(펼친 그룹 줄 14개)
    assert v["skillOff"]["rows"] == 1 and v["skillOff"]["text"].startswith("imp")  # 종류와 상태가 함께 적용
    assert v["skillOff"]["counts"] == ["4", "1", "0"]  # 상태 개수는 지금 종류 기준
    assert v["after"].endswith("개 표시 중") and v["after"].startswith("26")  # 필터 초기화 뒤 전체


def test_chip_counts_follow_kind_and_search():
    v = ui(BIG, """
      const c = function () { return find(box, cls(/(^| )tv-chip( |$)/)).map(function (x) { return x.children[2]._text; }); };
      const all = c();
      find(box, cls(/(^| )tv-kind( |$)/))[1].click();
      done({ all: all, tools: c() });
    """)
    assert v["all"] == ["23", "2", "1"] and v["tools"] == ["19", "1", "1"]


def test_risk_tags_external_is_red_and_missing_value_has_no_tag():
    v = ui(BIG, """
      type(box, "_");
      const web = rows(box).filter(function (r) { return /^web_get/.test(r.textContent); })[0];
      const mystery = rows(box).filter(function (r) { return /^mystery_tool/.test(r.textContent); })[0];
      const risks = function (r) { return walk(r, []).filter(cls(/(^| )tv-risk( |$)/)); };
      const rd = rows(box).filter(function (r) { return /^files_/.test(r.textContent); })[0];
      done({ ext: risks(web).map(function (e) { return e.className + "|" + e.textContent; }), none: risks(mystery).length,
             read: risks(rd).map(function (e) { return e.textContent; }),
             write: risks(rows(box).filter(function (r) { return /^workbench_create/.test(r.textContent); })[0]).map(function (e) { return e.textContent; }),
             sys: risks(rows(box).filter(function (r) { return /^shell_run/.test(r.textContent); })[0]).map(function (e) { return e.textContent; }) });
    """)
    assert v["ext"] == ["tv-risk tv-risk-ext|밖으로 나감"] and v["none"] == 0
    assert v["read"] == ["읽기만"] and v["write"] == ["쓰기"] and v["sys"] == ["서버·시스템 명령"]
    assert re.search(r"\.tv-risk-ext\{color:var\(--danger\)", CSS)  # 밖으로 나감은 붉은 글자


def test_status_is_text_and_color_together_and_attention_reason_stays_visible():
    v = ui(BIG, """
      type(box, "ut_");
      const bad = rows(box).filter(function (r) { return /^ut_bad/.test(r.textContent); })[0];
      const pill = walk(bad, []).filter(cls(/(^| )tv-pill( |$)/))[0];
      done({ pill: pill.className + "|" + pill.textContent, row: bad.textContent });
    """)
    assert v["pill"] == "tv-pill tv-st-warn|주의" and "승인 내용과 다름" in v["row"]


def test_detail_opens_on_click_and_closes_with_button_esc_and_second_click():
    v = ui(BIG, """
      type(box, "web_get");
      const detail = function () { return find(box, cls(/(^| )tv-detail( |$)/)); };
      rows(box)[0].click();
      const opened = { n: detail().length, label: detail()[0].getAttribute("aria-label"), text: detail()[0].textContent,
                       closeLabel: find(box, cls(/tv-dclose/))[0].getAttribute("aria-label"), focused: global.__focused === find(box, cls(/tv-dclose/))[0] };
      find(box, cls(/tv-dclose/))[0].click();
      const byButton = detail().length;
      rows(box)[0].click();
      let stopped = 0;
      find(box, cls(/(^| )tv( |$)/))[0].onkeydown({ key: "Escape", stopPropagation: function () { stopped++; } });
      const byEsc = { n: detail().length, stopped: stopped, back: global.__focused === rows(box)[0] };
      rows(box)[0].click(); rows(box)[0].click();
      const toggled = detail().length;
      rows(box)[0].click();
      find(box, cls(/tv-scrim/))[0].click();
      done({ opened: opened, byButton: byButton, byEsc: byEsc, toggled: toggled, byScrim: detail().length });
    """)
    assert v["opened"]["n"] == 1 and "web_get" in v["opened"]["label"] and "밖으로 나감" in v["opened"]["text"] and "외부 전송" in v["opened"]["text"]
    assert v["opened"]["closeLabel"] == "닫기" and v["opened"]["focused"] is True
    assert v["byButton"] == 0 and v["byEsc"] == {"n": 0, "stopped": 1, "back": True}
    assert v["toggled"] == 0 and v["byScrim"] == 0


def test_detail_shows_only_existing_fields():
    v = ui(data([], tools=[{"name": "bare", "state": "사용 중"}]), """
      type(box, "bare");
      rows(box)[0].click();
      done(find(box, cls(/tv-dl/))[0].children.map(function (e) { return e.textContent; }));
    """)
    assert "설명" not in v and "접근" not in v and "버전" not in v and "위험" not in v  # 없는 정보는 만들지 않는다
    assert "종류" in v and "상태" in v


def test_clear_button_and_reset_clear_the_query():
    v = ui(BIG, """
      const clear = find(box, cls(/tv-clear/))[0];
      const before = clear.hidden;
      type(box, "ut");
      const shown = clear.hidden;
      clear.click();
      done({ before: before, shown: shown, after: clear.hidden, value: input(box).value, label: clear.getAttribute("aria-label") });
    """)
    assert v == {"before": True, "shown": False, "after": True, "value": "", "label": "검색어 지우기"}


def test_long_names_are_ellipsized_by_css_and_100_items_render_in_one_pass():
    for sel in (r"\.tv-name\{[^}]*text-overflow:ellipsis[^}]*white-space:nowrap", r"\.tv-desc\{[^}]*text-overflow:ellipsis", r"\.tv-main\{[^}]*min-width:0"):
        assert re.search(sel, CSS), sel
    many = data([("파일", [tool(f"files_{i}", desc="긴 설명 " * 80) for i in range(100)])])
    t0 = time.time()
    v = ui(many, """
      const first = { rows: rows(box).length, heads: headInfo(box).length, nodes: walk(box, []).length };
      type(box, "files_");
      done({ first: first, searched: rows(box).length, desc: rows(box)[0].children[1].children[1]._text.length });
    """)
    assert time.time() - t0 < 10
    assert v["first"]["rows"] == 0 and v["first"]["heads"] == 1  # 접힌 그룹은 줄을 만들지 않아 첫 화면이 가볍다
    assert v["searched"] == 100 and v["desc"] <= 200  # 100개도 한 번에 그리고, 설명은 잘린다


def test_search_box_style_matches_the_agreed_mockup():
    box = re.search(r"\.tv \.tv-input\{[^}]*\}", CSS).group(0)
    assert "height:44px" in box and "border-radius:12px" in box and "border:2px solid var(--tv-ink-line)" in box
    assert "padding:0 44px 0 46px" in box and "font-size:15px" in box
    assert "--tv-ink-line:#34477A" in CSS and CSS.count("--tv-ink-line:#9DB0E8") == 2
    assert re.search(r"\.tv \.tv-input::placeholder\{font-size:11px;color:var\(--muted\)", CSS)
    assert "box-shadow:0 0 0 4px var(--tv-ink-glow)" in CSS
    assert 'SEARCH_HINT = "이름이나 설명으로 찾기"' in SRC


def test_group_colors_match_the_table_in_light_and_dark_and_skills_share_pink():
    light = CSS[CSS.index(":root{--tv-blue-bg"):].split("\n")[0]
    dark = CSS[CSS.index("body.theme-dark{--tv-blue-bg"):].split("\n")[0]
    system = CSS[CSS.index("body.theme-system{--tv-blue-bg"):].split("\n")[0]
    for name, bg, fg in (("blue", "E6F1FB", "185FA5"), ("purple", "EEEDFE", "534AB7"), ("teal", "E1F5EE", "0F6E56"),
                         ("coral", "FAECE7", "993C1D"), ("pink", "FBEAF0", "993556")):
        assert f"--tv-{name}-bg:#{bg};--tv-{name}-fg:#{fg}" in light
    for name, bg, fg in (("blue", "0C447C", "B5D4F4"), ("purple", "3C3489", "CECBF6"), ("teal", "085041", "9FE1CB"),
                         ("coral", "712B13", "F5C4B3"), ("pink", "72243E", "F4C0D1")):
        assert f"--tv-{name}-bg:#{bg};--tv-{name}-fg:#{fg}" in dark
        assert f"--tv-{name}-bg:#{bg};--tv-{name}-fg:#{fg}" in system  # 시스템 다크도 같은 값
    v = ui(BIG, "done(find(box, cls(/(^| )tv-gic( |$)/)).map(function (e) { return e.className; }));")
    assert v[-1] == v[-2] == "tv-gic tv-c-pink"  # 스킬 두 그룹은 같은 분홍
    assert "tv-c-blue" in v[0] and "tv-c-purple" in v[1] and "tv-c-teal" in v[2]


def test_accessibility_attributes_and_motion_setting():
    v = ui(BIG, """
      const btns = find(box, function (e) { return e.tagName === "BUTTON"; });
      done({ heads: heads(box).every(function (h) { return h.getAttribute("aria-expanded") !== undefined && h.tagName === "BUTTON"; }),
             kinds: find(box, cls(/(^| )tv-kind( |$)/)).map(function (b) { return b.getAttribute("aria-pressed"); }),
             chips: find(box, cls(/(^| )tv-chip( |$)/)).map(function (b) { return b.getAttribute("aria-pressed"); }),
             inputLabel: input(box).getAttribute("aria-label"), allButtons: btns.every(function (b) { return b.type === "button"; }) });
    """)
    assert v["heads"] is True and v["kinds"] == ["true", "false", "false"] and v["chips"] == ["false"] * 3
    assert v["inputLabel"] == "도구와 스킬 검색" and v["allButtons"] is True
    assert re.search(r"@media \(prefers-reduced-motion:reduce\)\{\.tv-list,\.tv-detail,\.tv-chev\{animation:none!important;transition:none!important\}", CSS)
    assert re.search(r"\.tv-chips\{[^}]*overflow-x:auto", CSS)  # 좁으면 상태 알약 줄을 가로로 넘긴다


def test_no_server_requests_no_markup_insertion_and_empty_state():
    assert "innerHTML" not in SRC and "insertAdjacentHTML" not in SRC and "outerHTML" not in SRC
    assert "fetch(" not in SRC and "api(" not in SRC and "XMLHttpRequest" not in SRC
    assert "http://" not in SRC.replace("http://www.w3.org/2000/svg", "") and "https://" not in SRC
    v = ui(data([]), "done({ text: box.textContent, rows: rows(box).length });")
    assert "도구와 스킬이 없습니다." in v["text"] and v["rows"] == 0


def test_preview_file_is_current_fake_only_and_has_no_external_address():
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("make_tools_preview", root / "scripts" / "make_tools_preview.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    text = (root / "reports" / "tools-screen" / "preview.html").read_text(encoding="utf-8")
    assert text == mod.build(), "미리보기가 오래됨: python scripts/make_tools_preview.py 로 다시 만든다"
    assert not re.search(r"(src|href)=\"https?://", text) and "@import" not in text and "url(http" not in text
    assert "/Users/" not in text and "~/.ohbuba" not in text  # 경로와 실제 홈 흔적 없음
