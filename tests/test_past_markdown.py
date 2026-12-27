"""지난 대화를 이어서 열 때도 답변이 마크다운으로 보인다."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from fakes import make_rig
from ohbuba.gateway.web.run import history_api

JS = (Path(__file__).parent.parent / "src/ohbuba/gateway/web/static/app.js").read_text(encoding="utf-8")
NODE = shutil.which("node")

ANSWER = "초안은 **외부 앱** 설명입니다.\n\n- 읽기만 합니다\n- `send` 는 묻습니다\n\n첫 줄\n둘째 줄"


def _open(tmp_path, *messages):
    rig = make_rig(tmp_path, [])
    log = rig.kernel._session_log
    for n, (role, text) in enumerate(messages):
        log.record("s", "/p", role, text, ts=time.time() + n, conversation_id="c", channel="web", kind="chat")
    status, body = history_api(rig.kernel, None, "open", {"id": "c"}, True)
    assert status == 200
    return body["messages"]


def _no_live_tag(html: str) -> bool:
    return "<script" not in html.lower()


def test_open_adds_html_to_assistant_messages_only(tmp_path):
    user, bot = _open(tmp_path, ("user", "**내 글**\n- 그대로"), ("assistant", ANSWER))
    assert "html" not in user and user["text"] == "**내 글**\n- 그대로"
    assert bot["text"] == ANSWER  # 원문 필드는 그대로
    assert "<strong>외부 앱</strong>" in bot["html"] and "<code>send</code>" in bot["html"]
    assert "<ul><li>읽기만 합니다</li>" in bot["html"].replace("\n", "")
    assert "첫 줄<br>둘째 줄" in bot["html"]


def test_open_escapes_tags_written_in_the_answer(tmp_path):
    text = "본문 <script>alert(1)</script> 끝"
    (bot,) = _open(tmp_path, ("assistant", text))
    assert _no_live_tag(bot["html"]) and "&lt;script&gt;alert(1)&lt;/script&gt;" in bot["html"]
    assert not _no_live_tag(f"<p>{text}</p>")  # 원문을 그대로 넣는 틀린 구현은 적발된다


@pytest.mark.skipif(NODE is None, reason="미실시: node가 없어 화면 스크립트를 돌릴 수 없음")
def test_draw_past_uses_html_for_answers_and_text_for_everything_else():
    start = JS.index("  function drawPast(messages) {")
    end = JS.index("  window.OhbubaChat", start)
    messages = [{"role": "user", "text": "<b>나</b>", "html": "<p>무시</p>"},
                {"role": "assistant", "text": "**답**", "html": "<p><strong>답</strong></p>"},
                {"role": "assistant", "text": "**옛 서버**"}]
    code = """
function foldWork() {}
function el(tag, cls, text) {
  return { cls: cls, textContent: text === undefined ? "" : text, innerHTML: null, kids: [], appendChild(k) { this.kids.push(k); } };
}
var chat = el("div", "chat");
function noticeIcon() {} function foldWork() {} function scrollDown() {}
""" + JS[start:end] + """
drawPast(__MESSAGES__);
const dump = (n) => ({ cls: n.cls, text: n.textContent, html: n.innerHTML, kids: n.kids.map(dump) });
console.log(JSON.stringify(dump(chat).kids.slice(1)));
""".replace("__MESSAGES__", json.dumps(messages))
    result = subprocess.run([NODE, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    me, new, old = json.loads(result.stdout)
    assert (me["cls"], me["text"], me["html"], me["kids"]) == ("msg me", "<b>나</b>", None, [])
    assert [k["html"] for k in new["kids"]] == ["<p><strong>답</strong></p>"]  # 답변 아래 줄은 붙이지 않는다
    assert [(k["html"], k["text"]) for k in old["kids"]] == [(None, "**옛 서버**")]
