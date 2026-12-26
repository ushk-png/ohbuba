"""설정 화면 모양 개선: 칸을 벗어나거나 Enter를 누르면 저장(틀린 값은 거절), 한글 조합 중 Enter 무시, 공용 폭.
화면 스크립트의 해당 부분을 node의 가짜 DOM에서 그대로 돌린다. 서버의 확인 카드 규칙은 test_settings_basic_screen.py가 본다."""

from __future__ import annotations

from test_2f5_ui_polish import STATIC_DIR, run_ui

APP = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
CSS = (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def block(start, end="\n  }"):
    i = APP.index(start)
    return APP[i:APP.index(end, i) + len(end)]


def run(steps: str, reply: str = "{}"):
    """숫자 칸(지금 값 50) 하나를 만들고 steps를 돌린다. posts는 서버로 보낸 값, note는 칸 아래 한 줄."""
    code = f"""
      {block("  var rendering = false, fieldNote = {};", ";")}
      {block("  function bindCommit(ctl, commit) {")}
      {block("  function saveField(key, numeric, text, original) {")}
      var posts = [], renders = 0, on = {{}};
      function renderSettings() {{ renders++; }}
      function saveChange(key, value) {{ posts.push([key, value]); return {{ then: function (f) {{ f({reply}); }} }}; }}
      var ctl = {{ value: "50", dataset: {{}}, addEventListener: function (n, f) {{ on[n] = f; }} }};
      bindCommit(ctl, function (text, original) {{ return saveField("budget.daily_usd", true, text, original); }});
      function key(extra) {{ on.keydown(Object.assign({{ key: "Enter", preventDefault: function () {{}} }}, extra || {{}})); }}
      {steps}
      done({{ posts: posts, note: fieldNote["budget.daily_usd"] || null }});
    """
    out, _ = run_ui(code)
    return out


def test_leaving_the_field_or_enter_saves_a_valid_number_once():
    out = run('ctl.value = "60"; on.blur();')
    assert out == {"posts": [["budget.daily_usd", 60]], "note": {"text": "저장됨"}}
    assert run('ctl.value = "70"; key(); on.blur();')["posts"] == [["budget.daily_usd", 70]]  # Enter 뒤의 blur는 다시 보내지 않는다
    assert run("on.blur(); key();")["posts"] == []  # 바꾸지 않았으면 보내지 않는다
    assert run('ctl.value = "60"; rendering = true; on.blur();')["posts"] == []  # 화면을 다시 그리는 중의 blur


def test_enter_during_korean_composition_does_not_save():
    assert run('ctl.value = "60"; key({ isComposing: true }); key({ keyCode: 229 });')["posts"] == []


def test_wrong_values_are_refused_with_a_reason_and_the_old_value():
    for typed in ('""', '"   "'):
        out = run(f"ctl.value = {typed}; on.blur();")
        assert out["posts"] == [] and out["note"]["bad"] and "원래 값: 50" in out["note"]["text"]
    out = run('ctl.value = "-5"; on.blur();', reply='{ error: "범위를 벗어남" }')
    assert out["note"]["bad"] and "범위를 벗어남" in out["note"]["text"] and "원래 값: 50" in out["note"]["text"]


def test_security_value_waits_for_the_confirm_card():
    out = run('ctl.value = "60"; key();', reply='{ confirm: { id: "c", items: [] } }')
    assert "확인 카드" in out["note"]["text"] and "저장됨" not in out["note"]["text"]
    save = block("  function saveChange(key, value) {")
    assert "showConfirmCard(r.confirm); note.textContent = \"\"; loadSettings(); return r;" in save


def test_no_save_buttons_remain_and_both_screens_share_the_width():
    page = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert "web-port-save" not in page and '"저장")' not in block("  function settingRow(key, value, group) {")
    assert "--panel-w:46rem" in CSS
    assert ".panel.main-panel>*{max-width:var(--panel-w)" in CSS and ".set-col{max-width:var(--panel-w)" in CSS
    assert 'class="set-col"' in page


def test_fixed_settings_sit_in_the_last_fold_of_advanced():
    adv = block("  function appendAdvanced(box, values, valueOf) {")
    assert adv.index('advGroup("그 밖"') < adv.index('advGroup("고정"') and '.kind === "fixed" ? "고정"' in adv
