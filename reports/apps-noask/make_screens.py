"""설정의 외부 앱 구역을 실제 화면 코드(index.html·app.css·app.js·appsview.js)로 헤드리스 Chrome에서 찍는다.

서버 응답은 가짜 자료로 대신한다(fetch·EventSource를 바꿔 끼움). 실제 계정·경로는 쓰지 않는다.
사용: PYTHONPATH=src:tests python reports/apps-noask/make_screens.py <Chrome 실행 파일>
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATIC = HERE.parents[1] / "src" / "ohbuba" / "gateway" / "web" / "static"


def app(name, **kw):
    return {"name": name, "version": "1.2.3", "state": "켜짐", "enabled": True, "mismatch": False, "approved": True,
            "tools": [f"app_{name}_search", f"app_{name}_report"], "use_count": 12, "fail_count": 1,
            "last_used": "2026-01-02T03:04:05Z", "mismatch_reason": "", "risk": "medium", "quiet_all": False, **kw}


APPS = {"local": True, "enabled": True, "label": "외부 앱", "apps": [
    app("research", quiet_all=True), app("notes", enabled=False, approved=False, tools=[], use_count=0, fail_count=0, last_used=""),
    app("charts", enabled=False, mismatch=True, mismatch_reason="도구 목록이 바뀜"),
    app("mailer", risk="high")]}


def config_response(tmp: Path) -> dict:
    """설정 화면의 틀을 채울 /api/config 응답. 임시 홈의 시험 웹 서버에서 받는다."""
    os.environ["OHBUBA_HOME"] = str(tmp / "home")
    from test_web import Rig

    rig = Rig()
    try:
        rig.login()
        return json.loads(rig.req("GET", "/api/config")[1])
    finally:
        rig.close()


def page(config: dict) -> str:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r'<script src="/([\w.]+)"></script>', html)
    html = re.sub(r"<script[^>]*></script>", "", html)
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    html = re.sub(r"<link[^>]*stylesheet[^>]*>", lambda m: "<style>" + css + "</style>", html)
    stub = """<script>
var Q = new URLSearchParams(location.hash.slice(1));
var APPS = __APPS__, CONFIG = __CONFIG__;
window.fetch = function (url) {
  var body = String(url).indexOf("/api/apps") === 0 ? APPS : String(url).indexOf("/api/config") === 0 ? CONFIG : String(url).indexOf("/api/connections") === 0 ? {csrf: "x"}
    : {items: [], last_seq: 0, conversations: [], rules: [], skills: [], tools: [], drafts: [], warnings: [], options: [], efforts: [], models: []};
  return Promise.resolve({ok: true, status: 200, json: function () { return Promise.resolve(JSON.parse(JSON.stringify(body))); }});
};
window.EventSource = function () { this.addEventListener = function () {}; this.close = function () {}; };
</script>""".replace("__APPS__", json.dumps(APPS, ensure_ascii=False)).replace("__CONFIG__", json.dumps(config, ensure_ascii=False).replace("</", "<\\/"))
    body = "".join("<script>" + (STATIC / n).read_text(encoding="utf-8") + "</script>" for n in scripts)
    opener = """<script>
var steps = [
  function () { document.body.className = "theme-" + (Q.get("theme") || "light") + " font-normal";
    var g = document.getElementById("guide"); if (g) g.hidden = true; document.getElementById("btn-settings").click(); },
  function () { var b = Array.from(document.querySelectorAll("#panel-settings button"))
      .find(function (x) { return x.textContent.indexOf("도구와 예약") !== -1; }); if (b) b.click(); },
  function () { document.body.className = "theme-" + (Q.get("theme") || "light") + " font-normal";
    var h = Array.from(document.querySelectorAll(".set-name")).find(function (x) { return x.textContent === "외부 앱"; });
    if (h) h.scrollIntoView();
    if (Q.get("add")) Array.from(document.querySelectorAll("button")).find(function (x) { return x.textContent === "외부 앱 추가"; }).click(); },
  function () { document.body.dataset.input = document.getElementById("input").value;
    document.activeElement && document.activeElement.blur(); }];
steps.forEach(function (f, i) { setTimeout(f, 200 * (i + 1)); });
</script>"""
    return html.replace("</body>", stub + body + opener + "</body>")


def main(chrome: str) -> None:
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        app_html = tmp / "app.html"
        app_html.write_text(page(config_response(tmp)), encoding="utf-8")

        def run(args: list[str], url: str, width: int, height: int) -> str:
            return subprocess.run([chrome, "--headless", "--disable-gpu", "--hide-scrollbars", "--force-prefers-reduced-motion",
                                   f"--user-data-dir={tmp / 'chrome'}", f"--window-size={width},{height}",
                                   "--virtual-time-budget=3000", *args, url],
                                  check=True, capture_output=True, timeout=60, text=True, encoding="utf-8").stdout

        for theme in ("light", "dark"):
            run([f"--screenshot={HERE / f'desktop-{theme}.png'}"], f"{app_html.as_uri()}#theme={theme}", 1100, 900)
            phone = tmp / f"phone-{theme}.html"
            phone.write_text(f'<body style="margin:8px"><iframe src="{app_html.as_uri()}#theme={theme}" '
                             'style="width:390px;height:900px;border:1px solid #999"></iframe></body>', encoding="utf-8")
            run([f"--screenshot={HERE / f'phone-{theme}.png'}"], phone.as_uri(), 500, 920)
        dom = run(["--dump-dom"], f"{app_html.as_uri()}#add=1", 1100, 900)
        print("추가 단추 뒤 입력창:", re.search(r'data-input="([^"]*)"', dom).group(1))


if __name__ == "__main__":
    main(sys.argv[1])
