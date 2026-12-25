"""실제 작업창 코드(index.html·app.css·workbench.js)를 헤드리스 Chrome으로 찍는다. 가짜 자료와 임시 홈만 쓴다.

서버 응답은 임시 홈에서 실제 workbench_api가 만든 것을 그대로 화면에 넘긴다(fetch만 대신한다). app.js는 싣지 않는다.
사용: PYTHONPATH=src:tests python reports/workbench-impl/make_screens.py <Chrome 실행 파일>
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


def payload(tmp: Path) -> dict:
    os.environ["OHBUBA_HOME"] = str(tmp / "home")
    from fakes import make_rig
    from ohbuba import workbench
    from ohbuba.gateway.web.run import workbench_api
    from ohbuba.models.fake import text_response

    (tmp / "ws").mkdir()
    rig = make_rig(tmp, [text_response("네, 사본에서 맞춰 보겠습니다.")])
    ask = "분기 보고서의 표를 정리하고 틀린 합계를 고쳐 줘. 원본 파일은 건드리지 말고 사본에서 해 줘."
    rig.kernel.handle(ask)
    tid = workbench.ai_create(title="분기 보고서 정리", goal="이번 주에 초안 마감", todo="원본 사본 만들기\n표 3 합계 맞추기\n고친 곳 적기",
                              done="표 이름 통일", conversation_id=rig.kernel.conversation_id, request=ask)["id"]
    for text in ("표의 합계가 원본과 같다", "고친 곳을 한 줄씩 적어 둔다"):
        workbench.apply("done_add", {"id": tid, "text": text})
    workbench.apply("check_toggle", {"id": tid, "index": 0})
    workbench.apply("chat", {"id": tid, "conversation_id": "removed"})
    workbench.apply("link_add", {"id": tid, "kind": "outputs", "value": "~/Documents/보고서/분기-3-사본.xlsx"})
    for title, status, todo, blocked in (("여행 일정 비교", "waiting", "가격표 만들기", ""),
                                         ("백업 폴더 정리", "todo", "폴더 목록 보기", "지울 폴더를 정해야 함"),
                                         ("독서 목록 만들기", "todo", "읽은 책 적기", "")):
        cid = workbench.ai_create(title=title, todo=todo, blocked=blocked)["id"]
        workbench.apply("update", {"id": cid, "status": status})
    workbench.apply("update", {"id": tid, "status": "doing"})
    return workbench_api(rig.kernel, None, "read", {})[1]


def page(data: dict) -> str:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    html = re.sub(r"<script[^>]*></script>", "", html)
    html = re.sub(r"<link[^>]*stylesheet[^>]*>", lambda m: "<style>" + (STATIC / "app.css").read_text(encoding="utf-8") + "</style>", html)
    stub = """<script>
var Q = new URLSearchParams(location.hash.slice(1));
document.body.className = "theme-" + (Q.get("theme") || "light") + " font-" + (Q.get("font") || "normal");
window.fetch = function (url) { var body = url === "/api/connections" ? {csrf: "x"} : DATA;
  return Promise.resolve({json: function () { return Promise.resolve(JSON.parse(JSON.stringify(body))); }}); };
var DATA = __DATA__;
localStorage.setItem("ohbuba.workcard", JSON.stringify({open: true, expanded: false, dismissed: []}));
document.getElementById("chat").innerHTML = '<div class="notice">대화창(가짜 자료)</div>';
</script>""".replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
    scripts = "".join("<script>" + (STATIC / n).read_text(encoding="utf-8") + "</script>" for n in ("workcard_logic.js", "workbench.js"))
    opener = """<script>setTimeout(function () { if (Q.get("detail")) document.querySelector(".wc-card").click();
  var d = document.getElementById("wc-detail"); if (Q.get("scroll")) d.scrollTop = Number(Q.get("scroll"));
  document.activeElement && document.activeElement.blur(); }, 200);</script>"""
    return html.replace("</body>", stub + scripts + opener + "</body>")


def main(chrome: str) -> None:
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        app = tmp / "app.html"
        app.write_text(page(payload(tmp)), encoding="utf-8")

        def shot(name: str, url: str, width: int, height: int) -> None:
            subprocess.run([chrome, "--headless", "--disable-gpu", "--hide-scrollbars", "--force-prefers-reduced-motion",
                            "--force-device-scale-factor=2", f"--user-data-dir={tmp / 'chrome'}", f"--window-size={width},{height}",
                            "--virtual-time-budget=2000", f"--screenshot={HERE / name}", url], check=True, capture_output=True, timeout=60)

        for theme in ("light", "dark"):
            for font in ("small", "normal", "large"):
                shot(f"detail-{font}-{theme}.png", f"{app.as_uri()}#theme={theme}&font={font}&detail=1", 1200, 1000)
            shot(f"list-{theme}.png", f"{app.as_uri()}#theme={theme}", 1200, 1000)
            shot(f"related-{theme}.png", f"{app.as_uri()}#theme={theme}&detail=1&scroll=900", 1200, 1000)
        phone = tmp / "phone.html"
        frames = "".join(f'<iframe src="{app.as_uri()}#{q}" style="width:390px;height:780px;border:1px solid #999"></iframe>'
                         for q in ("theme=light", "theme=light&detail=1", "theme=dark&detail=1"))
        phone.write_text(f'<body style="margin:8px;display:flex;gap:12px">{frames}</body>', encoding="utf-8")
        shot("phone.png", phone.as_uri(), 1210, 800)


if __name__ == "__main__":
    main(sys.argv[1])
