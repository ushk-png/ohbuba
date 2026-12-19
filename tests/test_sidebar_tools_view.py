"""사이드바 '연결된 도구' 보기(읽기 전용) 시험: 자리, 글자 그대로 넣기, 누르는 단추 없음, 이미 있는 읽기 엔드포인트만 씀."""

from __future__ import annotations

import json

from fakes import FakeClock
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.gateway.web.server import WebServer
from test_2f5_ui_polish import EVIL, STATIC_DIR, login, run_ui, web_req
from test_ui_rework import APP_JS, HTML

BUILTIN = {"count": 1, "groups": [{"kind": "파일", "tools": [{"name": "files_read", "description": "파일을 읽는다.",
                                                           "access": "읽기 전용", "risk": "읽기"}]}]}
TOOLS = {"count": 3, "enabled": True, "items": [
    {"name": "csv_sum", "state": "사용 중", "mismatch": False, "risk": "중간", "description": EVIL},
    {"name": "old_tool", "state": "승인 내용과 다름", "mismatch": True, "risk": "높음"},
    {"name": "new_tool", "state": "검토 대기", "description": "", "draft": True}]}
SKILLS = {"count": 1, "enabled": True, "items": [{"name": EVIL, "state": "사용 중"}]}  # 원격 목록(이름·상태만)


def _render(data_js: str):
    return run_ui(f"""
      const box = document.createElement("div");
      OhbubaTools.render(box, {data_js});
      const all = walk(box, []);
      done({{ text: box.textContent, tags: all.map(function (e) {{ return e.tagName; }}),
              titles: all.filter(function (e) {{ return e.className === "tv-title"; }}).map(function (e) {{ return e._text; }}),
              rows: all.filter(function (e) {{ return e.className === "tv-row"; }}).map(function (e) {{ return e.textContent; }}),
              warn: all.filter(function (e) {{ return /warn/.test(e.className); }}).map(function (e) {{ return e._text; }}) }});
    """, ("toolsview.js",), with_fetch=True)


def test_lists_user_tools_and_skills_as_plain_text_with_no_buttons_and_no_requests():
    value, html, fetched = _render(f"{{ builtin: {json.dumps(BUILTIN)}, tools: {json.dumps(TOOLS)}, skills: {json.dumps(SKILLS)} }}")
    assert html == [] and fetched == []  # 마크업으로 넣지 않고, 그리기만으로는 서버에 아무것도 보내지 않는다
    assert value["titles"] == ["내장 도구 (1)", "사용자 도구 (3)", "스킬 (1)"]
    assert value["rows"][0] == "files_read읽기 전용읽기파일을 읽는다."
    assert value["rows"][1].startswith("csv_sum사용 중위험 중간") and EVIL in value["rows"][1]  # 설명도 글자 그대로
    assert value["rows"][2].startswith("old_tool⚠ 승인 내용과 다름")
    assert value["rows"][3].startswith("new_tool검토 대기")
    assert value["rows"][4] == EVIL + "사용 중"  # 원격 목록(이름·상태만)
    assert value["warn"] == ["⚠ 승인 내용과 다름"]  # 승인과 달라 꺼진 것만 경고 표시
    assert "검토 대기" in value["text"]
    assert not any(t in ("BUTTON", "A", "SCRIPT", "IMG", "INPUT") for t in value["tags"])  # 읽기 전용: 누르는 것이 없다


def test_shows_loading_errors_off_and_empty_states():
    value, html, _ = _render("null")
    assert html == [] and value["text"] == "불러오는 중…"
    value, _, _ = _render('{ error: "연결된 도구 화면을 쓸 수 없습니다" }')
    assert value["text"] == "목록을 불러오지 못했습니다: 연결된 도구 화면을 쓸 수 없습니다"
    value, _, _ = _render('{ builtin: { count: 0, groups: [] }, tools: { count: 0, items: [], enabled: false },'
                          ' skills: { count: 0, items: [], enabled: true } }')
    assert "사용자 도구 기능이 꺼져 있습니다." in value["text"] and "만든 도구 없음" in value["text"]
    assert "스킬 없음. 필요하면 대화에서 만들거나 나중에 기본 스킬을 추가합니다." in value["text"] and value["rows"] == []


def test_sidebar_item_sits_first_in_the_nav_and_opens_a_read_only_panel():
    side = HTML[HTML.index('<aside id="sidebar"'):HTML.index('</aside>', HTML.index('<aside id="sidebar"'))]
    assert side.index('id="sb-q"') < side.index('id="sb-tools"') < side.index('id="sb-schedule"')  # 기능 목록의 맨 위
    assert 'aria-controls="panel-tools"' in side and ">연결된 도구<" in side
    panel = HTML[HTML.index('<aside id="panel-tools"'):HTML.index('</aside>', HTML.index('<aside id="panel-tools"'))]
    assert 'data-close="panel-tools"' in panel and 'id="tools-view"' in panel
    assert "<input" not in panel and panel.count("<button") == 1  # 닫기 단추 하나뿐
    assert HTML.index('src="/ui.js"') < HTML.index('src="/toolsview.js"') < HTML.index('src="/app.js"')
    load = APP_JS.split("function loadToolsView", 1)[1].split("\n  }", 1)[0]
    assert '"/api/connected-tools"' in load and "api(\"/api/connected-tools\", " not in load  # 읽기(GET)만
    assert '"panel-tools": "sb-tools"' in APP_JS  # 닫기·Esc가 다른 패널과 같이 동작
    source = (STATIC_DIR / "toolsview.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source and "fetch(" not in source and "api(" not in source


def test_script_is_served_only_with_a_session():
    server = WebServer(WebAdapter(), port=0, clock=FakeClock())
    server.start()
    try:
        resp, raw = web_req(server.port, "GET", "/toolsview.js", cookie=login(server.port))
        assert resp.status == 200 and resp.getheader("Content-Type").startswith("text/javascript") and b"OhbubaTools" in raw
        assert web_req(server.port, "GET", "/toolsview.js")[0].status == 401
    finally:
        server.stop()
