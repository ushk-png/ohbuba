"""2F-45 PR-1: 보내기·정지 버튼 자리 바꾸기, 보내기 삼각형(파랑 배경), 자동 모드 버튼 문구의 줄표를 화살표로.

화면 파일(index.html, app.css, app.js)을 문자열로 확인하고, 작업 상태에 따른 버튼 바뀜은 실제 showProgress 함수를 node로 돌려 본다
(node가 없으면 그 시험만 건너뜀). 실제 모델 호출과 실제 홈 접근은 없다.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "src" / "ohbuba" / "gateway" / "web" / "static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "app.css").read_text(encoding="utf-8")
JS = (STATIC / "app.js").read_text(encoding="utf-8")


def button(html: str, ident: str) -> str:
    return re.search(rf'<button[^>]*id="{ident}".*?</button>', html, re.S).group(0)


def test_send_and_stop_buttons_sit_side_by_side_in_the_same_slot():
    send, stop = button(HTML, "btn-send"), button(HTML, "btn-stop-now")
    assert HTML.index(send) < HTML.index(stop)
    between = HTML[HTML.index(send) + len(send):HTML.index(stop)]
    assert between.strip() == ""  # 사이에 다른 요소가 없다: 둘은 같은 자리를 나눠 쓴다
    assert " hidden" not in send.split(">")[0] and " hidden" in stop.split(">")[0]  # 처음에는 보내기만 보인다


def test_send_icon_is_a_filled_triangle_and_names_are_kept():
    send, stop = button(HTML, "btn-send"), button(HTML, "btn-stop-now")
    assert 'aria-label="보내기"' in send and 'title="보내기"' in send
    assert 'aria-label="멈추기"' in stop and 'title="멈추기"' in stop  # 기존 이름 그대로
    path = re.search(r'<path d="([^"]+)"', send).group(1)
    assert path == "M7 4.500v15L20 12z"  # (7,4.5) → (7,19.5) → (20,12): 오른쪽을 향한 닫힌 삼각형
    assert 'fill="currentColor"' in send and 'stroke="none"' in send  # 채운 도형(화살표 선이 아님)
    assert "M12 19V6" not in send  # 옛 화살표 도형이 아니다


def css_value(selector_pattern: str, prop: str) -> list[str]:
    return [m.group(1) for rule in re.finditer(selector_pattern + r"\{([^}]*)\}", CSS)
            for m in [re.search(prop + r":([^;]+)", rule.group(1))] if m]


def test_send_button_uses_the_accent_color_and_is_the_same_44px_circle_as_stop():
    # 대화창 화면 개선: 원색 파랑 대신 --accent(밝게 #5A6890, 어둡게 #A9B6E0), 크기는 44px
    assert re.search(r"button\.send,button\.send:hover:not\(:disabled\)\{background:var\(--accent\);border-color:var\(--accent\);color:var\(--accent-fg\)\}", CSS)
    assert "body.theme-dark button.send" not in CSS
    assert "--accent:#5A6890;--accent-fg:#fff" in CSS and CSS.count("--accent:#A9B6E0;--accent-fg:#141828") >= 2
    # 크기: 마지막으로 적용되는 규칙끼리 같다(.send와 #btn-stop-now)
    assert css_value(r"\.send", "width")[-1] == css_value(r"#btn-stop-now", "width")[-1] == "44px"
    assert css_value(r"\.send", "height")[-1] == css_value(r"#btn-stop-now", "height")[-1] == "44px"
    assert css_value(r"\.send", "border-radius")[-1] == css_value(r"#btn-stop-now", "border-radius")[-1] == "50%"


def test_stop_click_handler_is_unchanged():
    assert 'api("/stop", {})' in JS and '$("btn-stop-now").onclick' in JS
    assert JS.count('$("btn-stop-now")') == 2  # onclick, hidden 토글 말고 다른 곳은 없다
    assert JS.count('$("btn-send")') == 2  # onclick, hidden 토글


NODE = shutil.which("node")


def run_states(kinds: list[str]) -> list[dict]:
    start = JS.index("  function showProgress(d) {")
    end = JS.index("  function tickProgress()", start)
    code = """
const els = {};
function $(id) { return els[id] || (els[id] = { hidden: false, textContent: "", className: "", classList: { toggle() {} } }); }
$("btn-stop-now").hidden = true;
var document = { dispatchEvent() {} };
var chat = { querySelectorAll() { return []; } }, progressData = null, progressShownAt = 0, progressTimer = null;
function setAgent() {} function refreshFiles() {} function scrollDown() {} function tickProgress() {}
var setTimeout = function () {}, setInterval = function () { return 1; }, clearInterval = function () {};
""" + JS[start:end] + """
const out = [];
for (const kind of __KINDS__) {
  showProgress({ step: { kind: kind, text: "x" } });
  out.push({ kind: kind, send: !$("btn-send").hidden, stop: !$("btn-stop-now").hidden });
}
console.log(JSON.stringify(out));
""".replace("__KINDS__", json.dumps(kinds))
    result = subprocess.run([NODE, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.skipif(NODE is None, reason="미실시: node가 없어 화면 스크립트를 돌릴 수 없음")
def test_stop_replaces_send_while_working_and_send_returns_when_done_stopped_or_paused_end():
    states = run_states(["work", "approval", "paused", "done", "work", "stopped", "work", "paused_end"])
    shown = [(s["kind"], "stop" if s["stop"] else "send") for s in states]
    assert shown == [("work", "stop"), ("approval", "stop"), ("paused", "stop"), ("done", "send"), ("work", "stop"),
                     ("stopped", "send"), ("work", "stop"), ("paused_end", "send")]
    assert all(s["send"] != s["stop"] for s in states)  # 둘이 함께 보이거나 함께 사라지지 않는다


def test_auto_mode_button_text_uses_an_arrow_instead_of_the_dash():
    text = re.search(r'id="btn-auto-off"[^>]*>([^<]*)<', HTML).group(1)
    assert text == "⚠ 자동 모드 켜짐 → 끄기"  # 다른 글자는 그대로
    assert "—" not in text and " - " not in text
