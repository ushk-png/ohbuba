"""위쪽 이름으로 처음 화면 가기, 작업 중 다른 대화의 읽기 전용 보기, 검색 결과 줄의 채널 표시. 화면 함수를 그대로 node에서 돌린다."""

from __future__ import annotations

import json

import pytest

from test_2f5_ui_polish import STATIC_DIR, run_ui
from test_panels_close_on_navigation import APP, HIST, _fn

HTML = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
CSS = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
PANELS = ["panel-settings", "panel-memory", "panel-schedule", "panel-tools"]
BUSY_HOME = "작업이 끝나거나 중지하면 새 대화로 갈 수 있어요"
BUSY_MOVE = "작업이 실행 중이라 이동할 수 없어요. 끝나거나 중지하면 이동할 수 있어요"


def stubs() -> str:
    openers = APP[APP.index("  var OPENERS = "):APP.index("\n", APP.index("  var OPENERS = "))]
    start = APP.index("  window.OhbubaPanels = {")
    panels = APP[start:APP.index("\n", start)]
    return f"""
      var els = {{}};
      function $(id) {{ if (!els[id]) {{ els[id] = document.createElement("div"); els[id].hidden = false; }} return els[id]; }}
      {openers}
      {_fn(APP, "closeMainPanels")}
      {panels}
      window.matchMedia = function () {{ return {{ matches: false }}; }};
      function now(v) {{ return {{ then: function (f) {{ f(v); }} }}; }}
      var state = {{}}, said = [], posted = [], viewed = [], continued = [];
      function note() {{}} function refresh() {{}}
    """


def go_home(*, messages: bool, reply: dict) -> dict:
    code = stubs() + "\n".join(_fn(HIST, n) for n in ("closeView", "closeDrawer", "goHome")) + f"""
      function post(body) {{ posted.push(body.op); return now({json.dumps(reply)}); }}
      window.OhbubaChat = {{ hasMessages: function () {{ return {json.dumps(messages)}; }}, say: function (t) {{ said.push(t); }} }};
      {json.dumps(PANELS)}.forEach(function (id) {{ $(id); }});
      goHome();
      done({{ hidden: {json.dumps(PANELS)}.map(function (id) {{ return $(id).hidden; }}), view: $("conv-view").hidden,
              posted: posted, said: said }});
    """
    return run_ui(code)[0]


@pytest.mark.parametrize("messages, reply, posted, said", [
    (True, {"message": "새 대화"}, ["new"], []),  # 내용이 있으면 새 대화
    (False, {}, [], []),  # 빈 대화는 판만 닫는다
    (True, {"error": "실행 중", "busy": True}, ["new"], [BUSY_HOME]),  # 작업 중이면 새 대화를 열지 않고 한 줄
], ids=["new", "empty", "busy"])
def test_the_name_goes_home(messages, reply, posted, said):
    out = go_home(messages=messages, reply=reply)
    assert out == {"hidden": [True] * 4, "view": True, "posted": posted, "said": said}


def test_both_names_are_keyboard_buttons():
    for button in ("btn-home", "sb-home"):
        assert f'<button type="button" id="{button}" class="brand-home" aria-label="처음 화면으로"' in HTML
    assert '$("btn-home").onclick = $("sb-home").onclick = goHome;' in HIST


def test_another_conversation_opens_read_only_while_a_task_runs():
    opened = {"conversation": {"deleted_ts": None}, "current": False, "busy": True, "messages": []}
    code = stubs() + _fn(HIST, "selectRow") + f"""
      function get() {{ return now({json.dumps(opened)}); }}
      function openView(id) {{ viewed.push(id); }} function continueChat(id) {{ continued.push(id); }}
      selectRow("c1");
      done({{ viewed: viewed, continued: continued }});
    """
    assert run_ui(code)[0] == {"viewed": ["c1"], "continued": []}


@pytest.mark.parametrize("view, disabled, why", [
    ({"busy": True, "deleted": False, "current": False}, True, BUSY_MOVE),
    ({"busy": False, "deleted": False, "current": False}, False, ""),
    ({"busy": True, "deleted": False, "current": True}, True, ""),
    ({"busy": False, "deleted": True, "current": False}, True, ""),
])
def test_continue_button_and_reason_in_the_read_only_view(view, disabled, why):
    code = stubs() + _fn(HIST, "setContinue") + f"""
      state.view = {json.dumps(view)};
      setContinue();
      done({{ disabled: !!$("cv-continue").disabled, why: $("cv-why").textContent, hidden: $("cv-why").hidden }});
    """
    assert run_ui(code)[0] == {"disabled": disabled, "why": why, "hidden": not why}


@pytest.mark.parametrize("channel, kind, tail", [
    ("web", "chat", ""), ("telegram", "chat", " · Telegram"), ("cli", "chat", " · CLI"), ("web", "scheduled", " · 예약"),
])
def test_search_hit_line_leaves_out_only_the_web_channel(channel, kind, tail):
    chan = HIST[HIST.index("  var CHAN = "):HIST.index("\n", HIST.index("  var CHAN = "))]
    code = f"""{chan}
      {_fn(HIST, "hitSub")}
      done([hitSub({{ ts: 0, channel: {json.dumps(channel)}, kind: {json.dumps(kind)} }}), new Date(0).toLocaleDateString("ko-KR")]);
    """
    line, date = run_ui(code)[0]
    assert line == date + tail


def test_only_the_conversation_text_is_one_pixel_smaller():
    assert "font-size:calc(1.035em - 1px)" in CSS and "font-size:calc(1.0667em - 1px)" in CSS
    assert "font-size:calc(1.1em - 1px)" in CSS
    assert ".msg.bot .body :is(.code,.table){font-size:calc(1em + 1px)}" in CSS
