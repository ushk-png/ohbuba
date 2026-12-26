"""임시 진단(곧 지움): 검사 서버의 Chrome으로 다음 한 걸음 카드 높이를 재고 화면 사진을 로그에 남긴다. 가짜 자료만 쓴다."""

import base64
import importlib.util
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NEW = ROOT / "src" / "ohbuba" / "gateway" / "web" / "static"
BASE = ROOT / "tests" / "_diag_base"

PROBE = """<script>setTimeout(function () {
  Array.prototype.forEach.call(document.querySelectorAll(".wc-open"), function (x) { if (x.textContent.indexOf("분기 보고서") !== -1) x.click(); });
  if (document.activeElement) document.activeElement.blur();
  var c = document.querySelector("#wc-detail .wc-next"), out = {card: c.getBoundingClientRect().height, width: window.innerWidth};
  function hit(sel, name) { var b = c.querySelector(sel); if (!b) return; var r = b.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    out[name] = {h: r.height, up: document.elementFromPoint(x, y - 21.5) === b, down: document.elementFromPoint(x, y + 21.5) === b}; }
  hit(".wc-main-btn", "button"); hit(".wc-link", "change");
  var msg = Q.get("theme") + " " + JSON.stringify(out);
  if (parent !== window) parent.postMessage(msg, "*"); else document.body.setAttribute("data-probe", msg);
}, 600);</script></body>"""


def test_diag(tmp_path, monkeypatch):
    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if chrome is None:
        return
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    spec = importlib.util.spec_from_file_location("base_screens", ROOT / "reports" / "workbench-impl" / "make_screens.py")
    screens = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(screens)
    data = screens.payload(tmp_path)
    shutil.copytree(NEW / "fonts", tmp_path / "fonts")

    def run(*args):
        return subprocess.run([chrome, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                               "--force-prefers-reduced-motion", "--force-device-scale-factor=1",
                               f"--user-data-dir={tmp_path / 'chrome'}", "--virtual-time-budget=3000", "--allow-file-access-from-files", *args],
                              check=True, capture_output=True, text=True, timeout=60).stdout

    for label, static in (("before", BASE), ("after", NEW)):
        screens.STATIC = static
        app = tmp_path / f"{label}.html"
        app.write_text(screens.page(data).replace('url("/fonts/', 'url("fonts/').replace("</body>", PROBE), encoding="utf-8")
        for theme in ("light", "dark"):
            url = f"{app.as_uri()}#theme={theme}&detail=1"
            phone = tmp_path / f"{label}-{theme}-phone.html"
            phone.write_text(f'<body style="margin:0"><iframe src="{url}" style="width:390px;height:844px;border:0"></iframe>'
                             '<script>addEventListener("message", function (e) { document.body.setAttribute("data-probe", e.data); });</script></body>',
                             encoding="utf-8")
            for device, target, size in (("desktop", url, "1200,900"), ("phone", phone.as_uri(), "500,844")):
                dom = run(f"--window-size={size}", "--dump-dom", target)
                found = re.search(r'data-probe="([^"]*)"', dom)
                print(f"PROBE {label} {device} {found.group(1) if found else 'none'}".replace("&quot;", '"'))
                if label == "after":
                    png = tmp_path / f"{device}-{theme}.png"
                    run(f"--window-size={size}", f"--screenshot={png}", target)
                    text = base64.b64encode(png.read_bytes()).decode()
                    for i in range(0, len(text), 8000):
                        print(f"PNG {device}-{theme} {text[i:i + 8000]}")
    print("CHROME", run("--version").strip())
    raise AssertionError("임시 진단: 로그에 값을 남기려고 일부러 실패")
