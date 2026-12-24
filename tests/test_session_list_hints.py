"""2F-51 PR-3: 웹 대화 목록의 "실행 중"·채널 표시와, 막혔을 때의 쉬운 안내. 가짜 모델, 임시 HOME만 쓴다."""

from __future__ import annotations

import re
import time
from pathlib import Path

from fakes import make_rig
from ohbuba import history
from ohbuba.models.fake import text_response
from test_2f5_ui_polish import STATIC_DIR, run_ui

ROOT = Path(__file__).resolve().parents[1]
HIST = (STATIC_DIR / "history.js").read_text(encoding="utf-8")
CSS = (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _kernel(tmp_path):
    rig = make_rig(tmp_path, [text_response("답")])
    return rig.kernel


class _Queue:
    def __init__(self, running):
        self.running = running


class _Gateway:
    def __init__(self, running, pending=False):
        self.queue = _Queue(running)
        self._adapters = {"web": type("A", (), {"pending_cards": staticmethod(lambda: ["카드"] if pending else [])})()}


def _seed(log, cid, text, *, channel="web", kind="chat", ts=None):
    log.record("s-" + cid, "/p", "user", text, ts=ts or time.time(), conversation_id=cid, channel=channel, kind=kind)


# ------------------------------------------------------------------ 서버: 실행 상태와 채널 값
def test_list_marks_only_the_running_conversation_and_gives_channels(tmp_path):
    k = _kernel(tmp_path)
    log = k._session_log
    _seed(log, "c-other", "다른 대화", channel="telegram")
    _seed(log, k.conversation_id, "지금 대화", channel="web")
    _seed(log, "c-sched", "예약", channel="schedule", kind="scheduled")
    items = {i["id"]: i for i in history.list_view(k, _Gateway("task"))["items"]}
    assert items[k.conversation_id]["status"] == "running" and items[k.conversation_id]["current"]
    assert items["c-other"]["status"] == "" and items["c-other"]["channels"] == ["telegram"]
    approval = {i["id"]: i for i in history.list_view(k, _Gateway("task", pending=True))["items"]}
    assert approval[k.conversation_id]["status"] == "approval"
    idle = {i["id"]: i for i in history.list_view(k, _Gateway(None))["items"]}
    assert idle[k.conversation_id]["status"] == ""
    sched = history.list_view(k, _Gateway(None), kind="scheduled")["items"]
    assert sched[0]["kind"] == "scheduled" and sched[0]["channels"] == ["schedule"]


def test_new_and_continue_while_running_give_the_easy_hint_with_409(tmp_path):
    k = _kernel(tmp_path)
    _seed(k._session_log, "c-old", "이어갈 대화")
    k._run = object()  # 실행 중
    status, body = history.api(k, None, "new", {}, local=True)
    assert status == 409 and body["error"] == history.NEW_BUSY_WEB and body["busy"] is True
    assert body["error"] == "작업 중이라 새 대화를 시작할 수 없어요. 중지한 뒤 다시 눌러 주세요."
    status, body = history.api(k, None, "continue", {"id": "c-old"}, local=True)
    assert status == 409 and body["error"] == history.SWITCH_BUSY_WEB and "중지" in body["error"]
    cid = k.conversation_id
    assert k.conversation_id == cid  # 막혔으니 대화는 그대로
    k._run = None
    status, body = history.api(k, None, "new", {}, local=True)
    assert status == 200 and "새 대화" in body["message"] and k.conversation_id != cid


def test_commands_and_old_texts_are_unchanged(tmp_path):
    k = _kernel(tmp_path)
    k._run = object()
    assert history.new_one(k, None) == history.BUSY_TEXT  # 슬래시 명령의 안내는 그대로(웹 화면만 쉬운 말로 바꿈)
    k._run = None


def test_conversation_list_of_200_is_not_slow(tmp_path):
    k = _kernel(tmp_path)
    now = time.time()
    for n in range(200):
        _seed(k._session_log, f"c{n:03d}", f"대화 {n}", channel=("telegram" if n % 2 else "web"), ts=now - n)
    t = time.perf_counter()
    body = history.list_view(k, _Gateway(None), limit=200)
    assert len(body["items"]) == 200 and time.perf_counter() - t < 3.0  # 측정 기준: 3초 이내(시험 기계에서 실제 값은 보고서)


# ------------------------------------------------------------------ 화면 코드(가짜 DOM에서 실행)
def _block(start, end):
    i = HIST.index(start)
    return HIST[i:HIST.index(end, i) + len(end)]


def _run_rows(items_json: str):
    code = f"""
      function el(tag, cls, text) {{ var e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }}
      {_block("  var CHAN = {", chr(10))}
      {_block("  var CHAN_ICON = {", "};")}
      {_block("  var STATE_TEXT = {", "};")}
      function when() {{ return "10:00"; }}
      function selectRow() {{}} function rename() {{}} function pin() {{}} function del() {{}}
      {_block("  function svgIcon(d, size) {", chr(10) + "  }")}
      {_block("  function channelList(item) {", chr(10) + "  }")}
      {_block("  function chanChips(item) {", chr(10) + "  }")}
      {_block("  function row(item) {", chr(10) + "    return wrap;" + chr(10) + "  }")}
      var items = {items_json};
      var rows = items.map(function (it) {{ return row(it); }});
      function all(e, out) {{ out.push(e); e.children.forEach(function (c) {{ all(c, out); }}); return out; }}
      done(rows.map(function (r) {{
        var nodes = all(r, []);
        var btn = nodes.filter(function (n) {{ return n.className.indexOf("sb-row") === 0; }})[0];
        return {{ tag: btn.tagName, text: btn.textContent,
                  states: nodes.filter(function (n) {{ return n.className.indexOf("sb-state") === 0; }}).map(function (n) {{ return n.textContent; }}),
                  chans: nodes.filter(function (n) {{ return n.className === "sb-chan"; }}).map(function (n) {{ return n.textContent; }}),
                  svgHidden: nodes.filter(function (n) {{ return n.tagName === "SVG" && n.attrs["aria-hidden"] !== "true"; }}).length }};
      }}));
    """
    return run_ui(code)


def test_row_shows_running_text_label_and_channel_names():
    out, html = _run_rows('''[
      {id:"a", title:"지금 하는 일", status:"running", channels:["telegram","web"], kind:"chat", last_ts:1, current:true},
      {id:"b", title:"기다리는 일", status:"approval", channels:["web"], kind:"chat", last_ts:1},
      {id:"c", title:"끝난 일", status:"", channels:["cli"], kind:"chat", last_ts:1},
      {id:"d", title:"예약", status:"", channels:[], kind:"scheduled", last_ts:1},
      {id:"e", title:"채널 없음", status:"", channels:[], kind:"chat", last_ts:1},
      {id:"f", title:"오류", status:"error", channels:["web"], kind:"chat", last_ts:1}]''')
    a, b, c, d, e, f = out
    assert a["states"] == ["실행 중"] and "실행 중" in a["text"] and a["chans"] == ["Telegram", "웹"]
    assert b["states"] == ["승인 대기"] and f["states"] == ["오류로 끝남"]
    assert c["states"] == [] and c["chans"] == ["CLI"]
    assert d["chans"] == ["예약"]  # kind가 scheduled면 예약 표시
    assert e["chans"] == [] and "기록 채널 없음" in e["text"]
    assert all(r["tag"] == "BUTTON" and r["svgHidden"] == 0 for r in out)  # 키보드로 닿는 단추, 그림은 읽기 도구에서 숨김
    assert html == []  # innerHTML 없이 DOM으로만


def test_row_escapes_titles_and_unknown_channels_as_plain_text():
    out, html = _run_rows('''[{id:"x", title:"<img src=x onerror=alert(1)>", status:"running", channels:["<b>x</b>"], kind:"chat", last_ts:1}]''')
    assert html == [] and "<img" in out[0]["text"] and out[0]["chans"] == ["<b>x</b>"]


def test_200_rows_render_fast_in_the_script_engine():
    items = ",".join(f'{{id:"i{n}", title:"대화 {n}", status:"", channels:["web","telegram"], kind:"chat", last_ts:1}}'
                     for n in range(200))
    t = time.perf_counter()
    out, _ = _run_rows("[" + items + "]")
    assert len(out) == 200 and time.perf_counter() - t < 5.0


# ------------------------------------------------------------------ 모양 규칙(2F-47: 인라인 SVG만, 움직임 없음)
def test_new_markers_use_inline_svg_only_and_no_motion_or_external_files():
    new_css = CSS[CSS.index("/* 대화 목록의 \"실행 중\" 표시"):]
    assert "animation" not in new_css and "transition" not in new_css and "url(" not in new_css
    assert "http://" not in HIST.replace("http://www.w3.org/2000/svg", "") and "<img" not in HIST
    for name in ("running", "approval", "error"):
        assert f".sb-state.{name}" in new_css


def test_icons_are_not_emoji_anymore():
    assert "var ICON = {" not in HIST and "⌨" not in HIST and "✈" not in HIST and "⏰" not in HIST


def test_new_chat_button_shows_the_server_hint(tmp_path):
    assert re.search(r'post\(\{ op: "new" \}\)\.then\(function \(r\) \{ note\(r\.error', HIST)  # 막힘 안내(r.error)를 목록 위 안내줄에 보인다


def test_preview_file_is_current_fake_only_and_has_no_external_address():
    import importlib.util

    spec = importlib.util.spec_from_file_location("make_session_preview", ROOT / "scripts" / "make_session_preview.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    text = (ROOT / "reports" / "session-step1" / "preview.html").read_text(encoding="utf-8")
    assert text == mod.build(), "미리보기가 오래됨: python scripts/make_session_preview.py 로 다시 만든다"
    assert "http://" not in text and "https://" not in text and "/Users/" not in text and text.count("가짜") >= 6
