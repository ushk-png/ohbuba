"""임시 진단(곧 지움): 화면 파일에 가짜 서버를 끼워 검사 서버의 Chrome으로 사진을 찍어 로그에 남긴다. 가짜 자료만 쓴다."""

import base64
import json
import re
import shutil
import subprocess
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "src" / "ohbuba" / "gateway" / "web" / "static"
NOW = 1798270000

STUB = """<script>
var SC = location.hash.indexOf("#one") === 0 ? "one" : location.hash.indexOf("full") >= 0 ? "full" : "two";
var DATA = __DATA__;
DATA.items.two.concat(DATA.items.one).forEach(function (i) { if (i.expires_at) i.expires_at = Date.now() / 1000 + 900; });
window.EventSource = function () { var l = {}; this.addEventListener = function (n, f) { l[n] = f; }; this.close = function () {}; };
window.fetch = function (url) {
  url = String(url); var b = {};
  if (url.indexOf("/api/state") === 0) b = DATA.state[SC];
  else if (url.indexOf("/api/history") === 0) b = { items: DATA.items[SC], last_seq: 9, local: true };
  else if (url.indexOf("/api/conversations") === 0) b = url.indexOf("op=open") >= 0 ? DATA.open : url.indexOf("kind=scheduled") >= 0 ? { items: [] } : DATA.list[SC];
  else if (url.indexOf("/api/model") === 0) b = { model: "grok-4.7", effort: "", models: [], efforts: [] };
  else if (url.indexOf("/api/commands") === 0) b = { commands: [] };
  return Promise.resolve({ ok: true, status: 200, json: function () { return Promise.resolve(JSON.parse(JSON.stringify(b))); } });
};
if (location.hash.indexOf("dark") >= 0) try { localStorage.setItem("ohbuba.theme", "dark"); } catch (e) {}
setTimeout(function () {
  if (location.hash.indexOf("dark") >= 0) document.body.className = document.body.className.replace(/theme-\\w+/, "") + " theme-dark";
  if (SC === "full") { var row = document.querySelector('.sb-row[data-id="old"]'); if (row) row.click(); }
}, 900);
</script>"""


def card(seq, cid, label, title, command):
    return {"seq": seq, "type": "card", "card_id": f"c{seq}", "title": title, "tool": "shell_run", "command_text": command,
            "impact": "원격에 반영됩니다", "reversible": "어려움", "reasons": [], "hash_prefix": "ab12cd34", "risk": "warning",
            "expires_at": NOW + 900, "state": "pending", "can_approve": True, "confirm_chars": 0, "risk_text": "밖으로 보냄",
            "conversation_id": cid, **({"conversation_label": label} if label else {})}


def conv(cid, title, status, multi, current=False):
    return {"id": cid, "title": title, "status": status, "current": current, "group": "오늘", "last_ts": NOW, "channels": ["web"],
            "kind": "chat", "pinned": False, **({"multi": True} if multi else {})}


def data():
    a = card(2, "A", "보고서 정리해 줘", "원격 저장소로 푸시", "git push origin report-draft")
    b = card(3, "B", "보고서 정리해 줘 그", "메일 보내기", "python send.py --to team")
    user = {"seq": 1, "type": "user", "text": "보고서 정리해 줘 그리고 보내줘", "who": "web-local"}
    old = conv("old", "지난주 회의록 요약", "", True)
    roster = [{"id": "A", "number": 1, "title": "보고서 정리해 줘 그리고 올…"}, {"id": "B", "number": 2, "title": "보고서 정리해 줘 그리고 보…"}]
    base = {"approval_mode": "high_only", "channels": {}, "pending_cards": []}
    def lst(*items):
        return {"items": list(items), "more": False, "next": len(items), "current": items[0]["id"], "scheduled_collapsed": True}

    return {"state": {"two": {**base, "conversations": roster, "viewed_conversation": "B"},
                      "full": {**base, "conversations": roster, "viewed_conversation": "B"}, "one": base},
            "items": {"two": [user, a, b], "full": [user], "one": [user, card(2, "A", "", "원격 저장소로 푸시", "git push origin report-draft")]},
            "list": {"two": lst(conv("B", "보고서 정리해 줘 그리고 보내줘", "approval", True, True),
                                conv("A", "보고서 정리해 줘 그리고 올려줘", "approval", True), old),
                     "full": lst(conv("B", "보고서 정리해 줘 그리고 보내줘", "running", True, True),
                                 conv("A", "보고서 정리해 줘 그리고 올려줘", "running", True), old),
                     "one": lst(conv("A", "보고서 정리해 줘 그리고 올려줘", "approval", False, True))},
            "open": {"conversation": {"title": "지난주 회의록 요약", "channels": ["web"], "deleted_ts": None}, "current": False,
                     "busy": True, "multi": True, "busy_why": "대화 2개가 모두 실행 중이라 이동할 수 없어요. 하나가 끝나거나 중지하면 이동할 수 있어요",
                     "messages": [{"id": 1, "role": "user", "text": "회의록 요약해 줘", "ts": NOW},
                                  {"id": 2, "role": "assistant", "text": "요약입니다. (가짜 답)", "ts": NOW}]}}


def test_diag(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        return
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    css = (STATIC / "app.css").read_text(encoding="utf-8").replace('url("/fonts/', 'url("fonts/')
    shutil.copytree(STATIC / "fonts", tmp_path / "fonts")
    page = re.sub(r'<link[^>]*app\.css[^>]*>', lambda m: "<style>" + css + "</style>", page)
    page = re.sub(r'<script src="/([\w.]+)"></script>',
                  lambda m: "<script>" + (STATIC / m.group(1)).read_text(encoding="utf-8") + "</script>", page)
    stub = STUB.replace("__DATA__", json.dumps(data(), ensure_ascii=False))
    page = page.replace("<head>", "<head>" + stub, 1)
    app = tmp_path / "app.html"
    app.write_text(page, encoding="utf-8")
    for name in ("two-light", "two-dark", "full-light", "one-light", "two-phone"):
        url = f"{app.as_uri()}#{name}"
        size, target = "1200,900", url
        if name.endswith("phone"):
            frame = tmp_path / "phone.html"
            frame.write_text(f'<body style="margin:0"><iframe src="{url}" style="width:390px;height:844px;border:0"></iframe>', encoding="utf-8")
            size, target = "500,844", frame.as_uri()
        png = tmp_path / f"{name}.png"
        subprocess.run([chrome, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", "--force-prefers-reduced-motion",
                        "--force-device-scale-factor=1", f"--user-data-dir={tmp_path / 'chrome'}", "--virtual-time-budget=5000",
                        "--allow-file-access-from-files", f"--window-size={size}", f"--screenshot={png}", target],
                       check=True, capture_output=True, timeout=60)
        text = base64.b64encode(png.read_bytes()).decode()
        for i in range(0, len(text), 8000):
            print(f"PNG {name} {text[i:i + 8000]}")
    raise AssertionError("임시 진단: 로그에 사진을 남기려고 일부러 실패")
