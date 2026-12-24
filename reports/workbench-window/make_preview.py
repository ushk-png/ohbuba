"""작업창(작업카드 화면) 제안 모양의 정적 미리보기 한 파일을 만든다: reports/workbench-window/preview.html.

src/ 아래는 바꾸지 않는다. 실제 화면의 스타일(app.css)을 그대로 끼우되 작업창 규칙(.workbench부터 "A2 6.5" 앞까지)만
같은 폴더의 proposed.css(제안)로 바꿔 끼운다. 도구 화면(tv-*) 부품은 app.css의 것을 그대로 쓴다. 가짜 자료만 쓴다.
다시 만들기: python reports/workbench-window/make_preview.py
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
APP_CSS = ROOT / "src" / "ohbuba" / "gateway" / "web" / "static" / "app.css"
OUT = HERE / "preview.html"
SIZES = {"small": 13.5, "normal": 15.0, "large": 18.0}


def split_css() -> tuple[str, str]:
    """(작업창 앞뒤를 이어 붙인 현재 CSS, 현재 작업창 규칙). 상태색 변수(--wc-*) 줄은 앞부분에 남긴다."""
    lines = APP_CSS.read_text(encoding="utf-8").split("\n")
    a = next(i for i, line in enumerate(lines) if line.startswith(".workbench{position:relative"))
    b = next(i for i, line in enumerate(lines) if line.startswith("/* A2 6.5"))
    return "\n".join(lines[:a] + lines[b:]), "\n".join(lines[a:b])


def audit(current: str) -> list[tuple[str, int]]:
    counts = Counter(v.strip() for v in re.findall(r"font-size:\s*([^;}]+)", current))
    return sorted(counts.items(), key=lambda kv: (kv[0].endswith("rem"), float(re.sub(r"[a-z]+$", "", kv[0]))))


def px(value: str, base: float) -> float:
    n = float(re.sub(r"[a-z]+$", "", value))
    return n * (16.0 if value.endswith("rem") else base)  # rem은 글자 크기 설정을 따르지 않는다(루트 16px)


def audit_table(rows: list[tuple[str, int]]) -> str:
    body = "".join(
        f"<tr><td>{v}</td><td>{n}</td>" + "".join(f'<td class="{"bad" if px(v, b) < 12 else ""}">{px(v, b):.1f}px</td>' for b in SIZES.values()) + "</tr>"
        for v, n in rows)
    return ('<table><thead><tr><th>현재 값</th><th>쓰인 곳</th><th>작게(13.5px)</th><th>보통(15px)</th><th>크게(18px)</th></tr></thead><tbody>'
            + body + "</tbody></table>")


def new_table() -> str:
    steps = [("--fs-s", ".9em", 0.9, "보조 글(날짜·알약·설명·도움말)"), ("--fs-m", "1em", 1.0, "본문(제목 줄·기준·단계·입력)"),
             ("--fs-l", "1.15em", 1.15, "작은 제목(창 제목·카드 제목)"), ("--fs-x", "1.4em", 1.4, "가장 큰 글(다음 할 일 버튼)")]
    body = "".join(f"<tr><td>{n}</td><td>{v}</td><td>{role}</td>" + "".join(f"<td>{m * b:.1f}px</td>" for b in SIZES.values()) + "</tr>" for n, v, m, role in steps)
    return ('<table><thead><tr><th>이름</th><th>값</th><th>쓰는 곳</th><th>작게(13.5px)</th><th>보통(15px)</th><th>크게(18px)</th></tr></thead><tbody>'
            + body + "</tbody></table>")


FRAME_CSS = """
html,body{height:100%;margin:0}body{display:block;overflow:hidden}
.pvapp{display:flex;height:100vh;min-width:0}
.stage{display:flex;flex-direction:column;flex:1 1 0;background:var(--bg);padding:1rem 1.2rem;gap:.8rem}
.stage h1{font-size:1.15em;margin:0}
.stage .day{color:var(--muted);font-size:.9em}
.bub{max-width:80%;border-radius:14px;padding:.6rem .9rem;background:var(--soft)}.bub.me{align-self:flex-end;background:var(--me)}
.ro{margin-top:auto;font-size:.9em;color:var(--muted)}
.pvopen{display:none}
.pvapp.solo .workbench{width:100%;border-left:0}
.pvapp.solo .stage{display:none}
.pvtoast{position:fixed;left:50%;bottom:1rem;transform:translateX(-50%);z-index:30;background:var(--fg);color:var(--bg);border-radius:12px;padding:.55rem .9rem;font-size:.9em}
[hidden]{display:none!important}
@media (max-width:700px){.pvopen{display:inline-flex}.pvapp .stage{min-width:0}}
"""

FRAME_BODY = """<div class="pvapp __SOLO__" id="pv">
<main class="stage" aria-label="대화창(가짜)"><h1 id="stage-title">분기 보고서의 표를 정리하고 틀린 합계를 고쳐 줘</h1><div class="day" id="stage-day">12월 24일</div>
<div class="bub me">표 3의 합계가 원본과 달라요.</div><div class="bub">네, 원본과 맞춰 보겠습니다. 표 3부터 다시 더해 볼게요.</div>
<button type="button" class="pvopen" onclick="document.getElementById('wb').hidden=false">작업창 열기</button>
<div class="ro" id="readout" aria-live="polite"></div></main>
<aside class="workbench" id="wb" aria-label="작업창">
<div class="wc-resize" id="grip" role="separator" aria-orientation="vertical" aria-label="작업창 폭 조절(왼쪽·오른쪽 화살표 키, 더블클릭은 기본 크기)" aria-valuemin="300" aria-valuenow="0" aria-valuemax="0" tabindex="0" title="끌어서 폭 조절 · 더블클릭: 기본 크기"></div>
<div class="wc-body tv">
<div class="wc-top"><h2>작업카드</h2><div><button type="button" class="icon-btn" aria-label="새 카드">＋</button></div></div>
<div class="tv-search"><span class="tv-search-ic"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg></span><input class="tv-input" id="q" type="search" placeholder="제목이나 다음 할 일로 찾기" aria-label="작업카드 찾기"></div>
<div class="tv-chips" id="chips"></div><div class="tv-result"><span id="count"></span></div>
<div id="list"></div></div>
<div class="wc-detail" id="detail" hidden aria-label="카드 상세"></div></aside>
<div class="pvtoast" id="toast" role="status" hidden></div></div>"""


def build() -> str:
    current, old_rules = split_css()
    proposed = (HERE / "proposed.css").read_text(encoding="utf-8")
    frame_js = (HERE / "frame.js").read_text(encoding="utf-8")
    css = current + "\n" + proposed + "\n" + FRAME_CSS
    tpl = ("<!doctype html><html lang=\"ko\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><style>"
           + css + "</style></head><body class=\"__CLS__\" data-mode=\"__MODE__\" data-open=\"__OPEN__\">" + FRAME_BODY + "<script>" + frame_js + "</script></body></html>")
    tpl_js = json.dumps(tpl, ensure_ascii=False).replace("</", "<\\/")
    rows = audit(old_rules)
    n_kinds, n_uses = len(rows), sum(n for _, n in rows)
    n_em = sum(1 for v, _ in rows if v.endswith("em") and not v.endswith("rem"))
    n_rem = sum(1 for v, _ in rows if v.endswith("rem"))
    return PAGE.replace("__TPL__", tpl_js).replace("__AUDIT__", audit_table(rows)).replace("__NEW__", new_table()).replace(
        "__SUMMARY__", f"현재 작업창 규칙({len(old_rules.splitlines())}줄)에는 글자 크기 값이 {n_kinds}가지(em {n_em}, rem {n_rem}), 모두 {n_uses}곳에 쓰입니다.")


PAGE = r"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>작업창 제안 모양 미리보기(가짜 자료)</title>
<style>
body{font-family:system-ui,-apple-system,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;margin:0;background:#eceae6;color:#222;line-height:1.5}
.bar{position:sticky;top:0;z-index:5;display:flex;gap:.5rem;flex-wrap:wrap;align-items:center;padding:.6rem 1rem;background:#fff;border-bottom:1px solid #ccc}
.bar button{padding:.35rem .8rem;border:1px solid #999;border-radius:8px;background:#fff;cursor:pointer;font:inherit}
.bar button[aria-pressed=true]{background:#2457d6;color:#fff;border-color:#2457d6}.bar .sep{width:1px;height:1.4rem;background:#ccc;margin:0 .3rem}
main{max-width:1180px;margin:0 auto;padding:0 1rem 3rem}h2{margin:2rem 0 .3rem;font-size:1.25rem}.note{font-size:.9rem;color:#555;margin:.2rem 0 .6rem}
table{border-collapse:collapse;background:#fff;font-size:.9rem;margin:.4rem 0}th,td{border:1px solid #ccc;padding:.25rem .6rem;text-align:left}td.bad{color:#b91c1c;font-weight:700}
.fwrap{margin:.6rem 0}.fwrap .cap{font-size:.9rem;display:flex;gap:.8rem;flex-wrap:wrap;align-items:baseline;margin-bottom:.2rem}.cap b{font-size:1rem}.cap .min{color:#0f6e56;font-weight:600}.cap .min.low{color:#b91c1c}
iframe{display:block;border:1px solid #aaa;background:#fff;max-width:100%}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(720px,1fr));gap:1rem}.grid iframe{width:100%;min-width:720px}
ul.spec{margin:.3rem 0 .3rem 1.2rem;padding:0;font-size:.95rem}
</style></head><body>
<div class="bar"><b>작업창 미리보기(가짜 자료)</b><span class="sep"></span><span>글자</span>
<button data-font="font-small" aria-pressed="false">작게 13.5px</button><button data-font="font-normal" aria-pressed="true">보통 15px</button><button data-font="font-large" aria-pressed="false">크게 18px</button>
<span class="sep"></span><span>화면색</span><button data-theme="theme-light" aria-pressed="true">밝게</button><button data-theme="theme-dark" aria-pressed="false">어둡게</button>
<span class="sep"></span><span>창 폭</span><button data-w="1140" aria-pressed="true">1140</button><button data-w="900" aria-pressed="false">900</button><button data-w="701" aria-pressed="false">701</button><button data-w="700" aria-pressed="false">700(손잡이 없음)</button><button data-w="375" aria-pressed="false">폰 375</button></div>
<main>
<p class="note">서버와 이어지지 않고 외부 주소를 쓰지 않습니다. 자료는 모두 가짜이며, <code>src/</code>는 바꾸지 않았습니다. 이 모양의 CSS는 <code>reports/workbench-window/proposed.css</code>입니다.</p>

<h2>1. 글자 크기: em 4단계</h2>
<p class="note">작업창 안의 글자 크기는 아래 4단계만 씁니다(em만, rem·px 없음). 단계가 붙은 요소를 서로 겹쳐 두지 않아 em이 곱해지지 않습니다. 가장 작은 단계는 작은 글자 설정(13.5px)에서 12.15px입니다.</p>
__NEW__
<p class="note">현재 모양: __SUMMARY__ 빨간 칸은 12px 아래입니다(em은 본문 글자가 부모일 때의 값이며, 겹치면 더 작아집니다. rem은 글자 크기 설정을 따르지 않는 16px 기준).</p>
__AUDIT__

<h2>2. 인터랙션이 되는 전체 모양(위 막대의 글자·화면색·창 폭이 적용됨)</h2>
<ul class="spec">
<li>카드를 누르면 상세가 열립니다. 상세 위쪽: <b>내가 요청한 것</b>(읽기 전용) · <b>끝났다고 볼 기준</b>(글을 눌러 고치고, 추가·지우기). 저장 형식은 바꾸지 않았고 모양만 보이는 가짜입니다(실제 필드 추가는 승인 뒤).</li>
<li>관련 자료의 대화는 "제목(첫 질문 앞 20자) · 날짜"입니다. 누르면 가운데 대화창이 그 대화로 바뀝니다. 지워진 대화는 "(지워진 대화)"로 누를 수 없습니다.</li>
<li>왼쪽 가장자리 손잡이(<code>role="separator"</code>): 끌기 · ←/→ 키(16px, Shift 64px) · Home/End · 더블클릭은 기본 크기 · 최소 300px · 대화창 최소 360px · 700px 이하에서는 없음.</li>
</ul>
<div class="fwrap"><div class="cap"><b>넓은 화면</b><span class="min" id="min-wide"></span></div><iframe id="f-wide" title="작업창 전체 모양" style="height:640px;width:1140px"></iframe></div>

<h2>3. 글자 크기 3가지 × 밝음·어두움(상세를 연 모양)</h2>
<p class="note">가장 작은 글자 크기를 각 칸이 직접 재서 보여 줍니다(12px 아래면 빨간색).</p>
<div class="grid" id="matrix"></div>

<h2>4. 좁은 화면(폰 375px, 아래에서 올라오는 시트)</h2>
<div class="fwrap"><div class="cap"><b>밝게 · 보통</b><span class="min" id="min-n1"></span></div><iframe id="f-n1" title="좁은 화면 밝게" style="width:375px;height:640px"></iframe></div>
<div class="fwrap"><div class="cap"><b>어둡게 · 작게</b><span class="min" id="min-n2"></span></div><iframe id="f-n2" title="좁은 화면 어둡게" style="width:375px;height:640px"></iframe></div>
</main>
<script>
var TPL=__TPL__;
var state={font:"font-normal",theme:"theme-light",w:1140};
function mk(frame,font,theme,mode,open){frame.srcdoc=TPL.replace("__CLS__",theme+" "+font).replace("__MODE__",mode).replace("__OPEN__",open?"1":"0").replace("__SOLO__",mode==="solo"?"solo":"");}
function measure(frame,out){try{var d=frame.contentDocument,min=1e9,who="";
 d.querySelectorAll("body *").forEach(function(el){if(el.closest("[hidden]"))return;var own=false;el.childNodes.forEach(function(n){if(n.nodeType===3&&n.textContent.trim())own=true});
  var isIn=el.tagName==="INPUT";if(!own&&!isIn)return;var r=el.getBoundingClientRect();if(!r.width&&!r.height)return;var fs=parseFloat(d.defaultView.getComputedStyle(el).fontSize);
  if(isIn&&el.placeholder){var pf=parseFloat(d.defaultView.getComputedStyle(el,"::placeholder").fontSize);if(pf<fs)fs=pf}
  if(fs<min){min=fs;who=el.className||el.tagName}});
 var o=document.getElementById(out);o.textContent="가장 작은 글자 "+min.toFixed(1)+"px ("+String(who).split(" ")[0]+")";o.className="min"+(min<12?" low":"")}catch(e){document.getElementById(out).textContent="재지 못함: "+e.message}}
function wire(id,out,font,theme,mode,open){var f=document.getElementById(id);f.onload=function(){setTimeout(function(){measure(f,out)},60)};mk(f,font,theme,mode,open)}
function main(){var f=document.getElementById("f-wide");f.style.width=Math.min(state.w,innerWidth-32)+"px";wire("f-wide","min-wide",state.font,state.theme,"wide",false)}
var fonts=[["font-small","작게 13.5px"],["font-normal","보통 15px"],["font-large","크게 18px"]],themes=[["theme-light","밝게"],["theme-dark","어둡게"]],mx=document.getElementById("matrix");
fonts.forEach(function(F){themes.forEach(function(T){var w=document.createElement("div");w.className="fwrap";var id="m-"+F[0]+"-"+T[0];
 w.innerHTML='<div class="cap"><b>'+F[1]+" · "+T[1]+'</b><span class="min" id="min-'+id+'"></span></div><iframe id="'+id+'" title="'+F[1]+" "+T[1]+'" style="height:600px"></iframe>';mx.appendChild(w);wire(id,"min-"+id,F[0],T[0],"solo",true)})});
wire("f-n1","min-n1","font-normal","theme-light","wide",true);wire("f-n2","min-n2","font-small","theme-dark","wide",true);
main();
document.querySelectorAll("[data-font]").forEach(function(b){b.onclick=function(){state.font=b.dataset.font;sync("data-font",b);main()}});
document.querySelectorAll("[data-theme]").forEach(function(b){b.onclick=function(){state.theme=b.dataset.theme;sync("data-theme",b);main()}});
document.querySelectorAll("[data-w]").forEach(function(b){b.onclick=function(){state.w=+b.dataset.w;sync("data-w",b);main()}});
function sync(attr,btn){document.querySelectorAll("["+attr+"]").forEach(function(x){x.setAttribute("aria-pressed",String(x===btn))})}
</script></body></html>
"""


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print("wrote", OUT.relative_to(ROOT))
