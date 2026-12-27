"""읽기 전용 보기가 평소 대화와 같은 모양인지: 대화창 안에 있고, 메시지를 지난 대화와 같은 함수로 그린다."""

from __future__ import annotations

import json

from test_2f5_ui_polish import STATIC_DIR, run_ui
from test_panels_close_on_navigation import APP, HIST, _fn

HTML = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
CSS = (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_read_only_view_sits_inside_the_chat_column():
    stage = HTML.index('<div id="stage" class="stage">')
    assert stage < HTML.index("</footer>", stage) < HTML.index('id="conv-view"') < HTML.index('id="panel-tools"')
    assert "~ .conv-view" not in CSS  # 사이드바 폭만큼 따로 밀면 여백이 두 번 빠져 칸이 좁아진다


def test_read_only_view_draws_messages_like_the_chat():
    messages = [{"id": 1, "ts": 0, "role": "user", "text": "<b>나</b>"},
                {"id": 2, "ts": 0, "role": "assistant", "text": "**답**", "html": "<p><strong>답</strong></p>"}]
    opened = {"conversation": {"title": "t", "deleted_ts": None}, "messages": messages, "busy": True, "current": False}
    code = f"""
      var els = {{}}, window = {{ OhbubaChat: {{}} }}, state = {{}}, CHAN = {{}};
      function $(id) {{ if (!els[id]) {{ els[id] = document.createElement("div"); document.createElement("div").appendChild(els[id]); }} return els[id]; }}
      function el(tag, cls, text) {{ var e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }}
      function foldWork() {{}}
      function get() {{ return {{ then: function (f) {{ f({json.dumps(opened)}); }} }}; }}
      function note() {{}} function setContinue() {{}} function closePanels() {{}} function closeDrawer() {{}}
      {_fn(APP, "pastNode")}
      window.OhbubaChat.pastNode = pastNode;
      {_fn(HIST, "openView")}
      openView("c1");
      done($("cv-body").children.map(function (n) {{
        var b = n.children[0];
        return [n.className, n.textContent, b ? b.className : ""];
      }}));
    """
    (me, bot), html = run_ui(code)
    assert me[:2] == ["msg me", "<b>나</b>"]
    assert bot[0] == "msg bot" and bot[2] == "body"
    assert html == ["<p><strong>답</strong></p>"]  # 답변만 서버가 만든 HTML, 내 말은 글자 그대로
