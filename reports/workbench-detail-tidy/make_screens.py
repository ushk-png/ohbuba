"""작업대 상세 화면을 헤드리스 Chrome으로 찍는다. 가짜 자료와 임시 홈만 쓴다(reports/workbench-impl의 방식).

사용: PYTHONPATH=src:tests python reports/workbench-detail-tidy/make_screens.py <Chrome 실행 파일>
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("base_screens", HERE.parent / "workbench-impl" / "make_screens.py")
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)


def data(tmp: Path) -> dict:
    out = base.payload(tmp)
    from ohbuba import workbench

    tid = next(t["id"] for t in workbench.load()["tasks"] if t["title"] == "분기 보고서 정리")
    workbench.apply("update", {"id": tid, "notes": "마감 전에 한 번 더 확인\n합계는 두 번 본다"})
    for i in range(1, 7):
        workbench.apply("log_add", {"id": tid, "text": f"표 {i} 확인함"})
    block = next(t["id"] for t in workbench.load()["tasks"] if t["title"] == "백업 폴더 정리")
    from fakes import make_rig
    from ohbuba.gateway.web.run import workbench_api

    (tmp / "two").mkdir()
    (tmp / "two" / "ws").mkdir()
    out = workbench_api(make_rig(tmp / "two", []).kernel, None, "read", {})[1]
    out["tasks"].sort(key=lambda t: {tid: 0, block: 1}.get(t["id"], 2))
    return out


def main(chrome: str) -> None:
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        app = tmp / "app.html"
        html = base.page(data(tmp))
        # 카드 번호(#c=)로 상세를 연다. 0: 진행 중, 1: 막힌 카드
        html = html.replace('document.querySelector(".wc-card").click();',
                            'window.OhbubaWorkcards.fill(document.createElement("div"), [DATA.tasks[Number(Q.get("c") || 0)].id])'
                            '.then(function () { var b = document.createElement("div"); '
                            'window.OhbubaWorkcards.fill(b, [DATA.tasks[Number(Q.get("c") || 0)].id]).then(function () { b.querySelector(".wc-bar").click(); }); });')
        app.write_text(html, encoding="utf-8")

        def shot(name: str, url: str, width: int, height: int) -> None:
            subprocess.run([chrome, "--headless", "--disable-gpu", "--hide-scrollbars", "--force-prefers-reduced-motion",
                            "--force-device-scale-factor=1", f"--user-data-dir={tmp / 'chrome'}", f"--window-size={width},{height}",
                            "--virtual-time-budget=3000", f"--screenshot={HERE / name}", url], check=True, capture_output=True, timeout=60)

        for theme in ("light", "dark"):
            shot(f"desktop-{theme}.png", f"{app.as_uri()}#theme={theme}&detail=1", 1040, 1700)
            phone = tmp / f"phone-{theme}.html"
            frames = "".join(f'<iframe src="{app.as_uri()}#theme={theme}&detail=1&c={c}" style="width:390px;height:2000px;border:1px solid #999"></iframe>'
                             for c in (0, 1))
            phone.write_text(f'<body style="margin:8px;display:flex;gap:12px">{frames}</body>', encoding="utf-8")
            shot(f"phone-{theme}.png", phone.as_uri(), 820, 2030)


if __name__ == "__main__":
    main(sys.argv[1])
