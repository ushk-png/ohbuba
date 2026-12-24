"""대화로 이동하면 가운데를 덮은 판(기억·예약작업·연결된 도구)이 닫힌다. 화면 스크립트의 함수를 그대로 node에서 돌린다."""

from __future__ import annotations

import json

import pytest

from test_2f5_ui_polish import STATIC_DIR, run_ui

HIST = (STATIC_DIR / "history.js").read_text(encoding="utf-8")
APP = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
PANELS = ["panel-memory", "panel-schedule", "panel-tools"]


def _fn(src: str, name: str) -> str:
    start = src.index(f"  function {name}(")
    line_end = src.index("\n", start)
    if src[start:line_end].count("{") == src[start:line_end].count("}"):  # 한 줄 함수
        return src[start:line_end]
    return src[start:src.index("\n  }", start) + 4]


def _run(action: str, *, opened: dict | None = None, reply: dict | None = None) -> dict:
    openers = APP[APP.index("  var OPENERS = "):APP.index("\n", APP.index("  var OPENERS = "))]
    functions = "\n".join([_fn(APP, "closeMainPanels"), *(_fn(HIST, n) for n in (
        "closePanels", "closeView", "closeDrawer", "selectRow", "continueChat", "newChat"))])
    code = f"""
      var els = {{}};
      function $(id) {{ if (!els[id]) {{ els[id] = document.createElement("div"); els[id].hidden = false; }} return els[id]; }}
      {openers}
      {functions}
      window.OhbubaPanels = {{ closeMain: closeMainPanels }};
      window.matchMedia = function () {{ return {{ matches: false }}; }};
      function now(v) {{ return {{ then: function (f) {{ f(v); }} }}; }}
      var state = {{}}, notes = [];
      function get() {{ return now({json.dumps(opened or {})}); }}
      function post() {{ return now({json.dumps(reply or {})}); }}
      function note(t) {{ notes.push(t); }}
      function refresh() {{}} function setOpen() {{}} function openView() {{}}
      Object.keys(OPENERS).forEach(function (id) {{ $(id); $(OPENERS[id]).setAttribute("aria-expanded", "true"); }});
      {action};
      done({{ hidden: {json.dumps(PANELS)}.map(function (id) {{ return $(id).hidden; }}),
              expanded: {json.dumps(PANELS)}.map(function (id) {{ return $(OPENERS[id]).getAttribute("aria-expanded"); }}), notes: notes }});
    """
    return run_ui(code)[0]


OTHER = {"conversation": {"deleted_ts": None}, "current": False, "busy": False, "messages": []}


@pytest.mark.parametrize("action, opened", [
    ('selectRow("c1")', OTHER),  # 다른 대화로 이동(이어가기)
    ('selectRow("c1")', {**OTHER, "current": True}),  # 이미 지금 대화
    ('continueChat("c1", [])', None),  # 읽기 보기의 이어가기 단추
    ("newChat()", None),
], ids=["select", "current", "continue", "new"])
def test_going_to_a_conversation_closes_all_three_panels(action, opened):
    out = _run(action, opened=opened)
    assert out["hidden"] == [True, True, True] and out["expanded"] == ["false", "false", "false"]


@pytest.mark.parametrize("action, opened, reply", [
    ('selectRow("c1")', {**OTHER, "busy": True}, {}),  # 실행 중이라 거절
    ('continueChat("c1", [])', {}, {"error": "작업이 실행 중입니다."}),
    ("newChat()", {}, {"error": "작업이 실행 중입니다."}),
], ids=["select_busy", "continue_rejected", "new_rejected"])
def test_panels_stay_open_when_the_move_is_rejected(action, opened, reply):
    out = _run(action, opened=opened, reply=reply)
    assert out["hidden"] == [False, False, False] and out["expanded"] == ["true", "true", "true"]
    assert any("실행 중" in n for n in out["notes"])
