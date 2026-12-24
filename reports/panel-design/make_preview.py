"""기억·예약작업 디자인 미리보기 두 파일을 만든다: memory/preview.html, schedule/preview.html.

실제 화면의 app.css와 ui.js를 끼워 넣고, 그리는 코드는 view.js(미리보기 전용), 자료는 가짜다. 외부 주소를 쓰지 않는다.
다시 만들기: python reports/panel-design/make_preview.py
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATIC = HERE.parents[1] / "src" / "ohbuba" / "gateway" / "web" / "static"

SCREENS = {
    "memory": ("기억", "모델이 저장한 기억입니다. 참고 자료로만 쓰이며 언제든 지우거나 되돌릴 수 있습니다."),
    "schedule": ("예약작업", "정한 시각마다 사용자가 없을 때 실행하는 작업입니다. 실행마다 저장한 지시문 그대로 실행하고, 상한(시간·비용·단계)에 닿으면 멈춥니다."),
}
EXTRA_CSS = """
body{margin:0;display:block}#box{padding:1rem;max-width:46rem;margin:0 auto}
.tv{display:flex;flex-direction:column;gap:.6rem}.tv .row{margin:0;flex-wrap:wrap}
.pv-li{background:var(--card);display:flex;flex-wrap:wrap;align-items:center}.pv-li .tv-item{flex:1;width:auto;min-width:0}
.pv-acts{display:flex;gap:.3rem;padding:0 .6rem;flex:none}.pv-warn{color:var(--tv-warn-fg)}.pv-dacts{margin-top:1rem}
@media (max-width:700px){.pv-li .tv-item{flex-basis:100%}.pv-acts{flex-basis:100%;justify-content:flex-end;padding:0 .6rem .45rem;flex-wrap:wrap}}
"""


def inner(key: str, theme: str = "theme-light", detail: bool = False) -> str:
    title, hint = SCREENS[key]
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    scripts = (STATIC / "ui.js").read_text(encoding="utf-8"), (HERE / "view.js").read_text(encoding="utf-8")
    head = f'<div class="panel-head"><h2>{title}</h2><button type="button" class="close">닫기</button></div><p class="hint">{hint}</p>'
    return ('<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<style>{css}{EXTRA_CSS}</style></head><body class="{theme}"><div id="box">{head}</div>'
            + "".join(f"<script>{s}</script>" for s in scripts)
            + f"<script>window.PV_DETAIL={str(detail).lower()};PV.{key}(document.getElementById('box'));</script></body></html>")


def page(key: str) -> str:
    title = SCREENS[key][0]
    inner_js = json.dumps(inner(key), ensure_ascii=False).replace("</", "<\\/")
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{title} 화면 미리보기(가짜 자료)</title>"
        "<style>body{font-family:system-ui,sans-serif;margin:0;background:#eee;color:#222}.bar{display:flex;gap:.5rem;flex-wrap:wrap;align-items:center;padding:.6rem 1rem;background:#fff;border-bottom:1px solid #ccc}"
        ".bar button{padding:.35rem .8rem;border:1px solid #999;border-radius:8px;background:#fff;cursor:pointer}.bar button[aria-pressed=true]{background:#2457d6;color:#fff;border-color:#2457d6}"
        "iframe{display:block;margin:1rem auto;border:1px solid #bbb;background:#fff;width:100%;height:80vh}</style></head><body>"
        "<div class=\"bar\"><b>미리보기(가짜 자료)</b><span>화면색</span>"
        '<button type="button" data-theme="theme-light" aria-pressed="true">밝게</button><button type="button" data-theme="theme-dark" aria-pressed="false">어둡게</button>'
        '<span>폭</span><button type="button" data-w="100%" aria-pressed="true">넓게</button><button type="button" data-w="375px" aria-pressed="false">폰(375px)</button></div>'
        f'<iframe id="f" title="{title} 화면"></iframe>'
        "<script>var INNER=" + inner_js + ";var f=document.getElementById('f');f.srcdoc=INNER;var theme='theme-light';"
        "function setTheme(){try{f.contentDocument.body.className=theme}catch(e){}}f.addEventListener('load',setTheme);"
        "function pressed(attr,b){document.querySelectorAll('['+attr+']').forEach(function(x){x.setAttribute('aria-pressed',String(x===b))})}"
        "document.querySelectorAll('[data-theme]').forEach(function(b){b.onclick=function(){theme=b.dataset.theme;setTheme();pressed('data-theme',b)}});"
        "document.querySelectorAll('[data-w]').forEach(function(b){b.onclick=function(){f.style.width=b.dataset.w;pressed('data-w',b)}});</script></body></html>"
    )


if __name__ == "__main__":
    for key in SCREENS:
        out = HERE / key / "preview.html"
        out.parent.mkdir(exist_ok=True)
        out.write_text(page(key), encoding="utf-8")
        print(f"wrote {key}/preview.html")
