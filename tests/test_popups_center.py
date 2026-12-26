"""확인·입력 창은 브라우저 기본 창(화면 위쪽)이 아니라 화면 가운데 창으로 뜬다. 확인을 눌러야만 참이 된다."""

from __future__ import annotations

import json
import re

import pytest

from test_2f5_ui_polish import STATIC_DIR, run_ui

CSS = (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_no_screen_uses_the_browser_dialogs():
    native = re.compile(r"window\.(confirm|alert|prompt)\(|(?<![\w.])(confirm|alert|prompt)\(")
    for path in STATIC_DIR.glob("*.js"):
        code = "\n".join(line.split("//")[0] for line in path.read_text(encoding="utf-8").split("\n"))
        assert not native.search(code), path.name
    assert native.search('if (!window.confirm("지울까요?")) return;') and native.search("alert(1)")  # 적발 확인


@pytest.mark.parametrize("rule", [".oh-confirm-back{", ".wc-cmd{", ".wc-ask-back{", ".guide{"])
def test_popups_are_centered_both_ways(rule):
    body = CSS[CSS.index("\n" + rule) + 1:].split("}")[0]
    assert "place-items:center" in body or ("align-items:center" in body and "justify-content:center" in body)


def _dialog(call: str, action: str):
    value, html = run_ui(f"""
      let listener = null, result = "pending";
      document.body = document.createElement("body");
      document.addEventListener = function (n, f) {{ listener = f; }};
      document.removeEventListener = function () {{ listener = null; }};
      El.prototype.remove = function () {{ this.removed = true; }};
      {call}.then(function (v) {{ result = v; }});
      const back = document.body.children[0], all = walk(back, []);
      const button = function (t) {{ return all.filter(function (e) {{ return e.tagName === "BUTTON" && e.textContent === t; }})[0]; }};
      const field = all.filter(function (e) {{ return e.tagName === "INPUT"; }})[0];
      const press = function (k, target) {{ listener({{ key: k, target: target, preventDefault() {{}}, stopPropagation() {{}} }}); }};
      const focused = global.__focused.tagName === "INPUT" ? "입력" : global.__focused.textContent;
      {action}
      setTimeout(function () {{ done({{ result: result, focused: focused, removed: !!back.removed, listening: !!listener }}); }}, 0);
    """)
    assert html == []
    return value


@pytest.mark.parametrize("action, result", [
    ('button("확인").click();', True), ('button("취소").click();', False), ('press("Escape");', False),
    ("back.onclick({ target: back });", False),
])
def test_confirm_is_true_only_on_the_ok_button_and_starts_on_cancel(action, result):
    out = _dialog('UI.confirm("지울까요?")', action)
    assert out == {"result": result, "focused": "취소", "removed": True, "listening": False}


def test_confirm_does_not_answer_by_itself():
    out = _dialog('UI.confirm("켤까요?")', 'press("Enter", back);')
    assert out["result"] == "pending" and not out["removed"]


@pytest.mark.parametrize("action, result", [
    ('field.value = "새 이름"; press("Enter", field);', "새 이름"), ('button("확인").click();', "옛 이름"), ('press("Escape");', None),
])
def test_prompt_returns_the_text_or_null(action, result):
    out = _dialog(f'UI.prompt("새 제목", {json.dumps("옛 이름")})', action)
    assert out["result"] == result and out["focused"] == "입력" and out["removed"]
