"""연결된 도구 화면(2F-47)의 정적 미리보기 한 파일을 만든다: reports/tools-screen/preview.html.

실제 화면의 스타일(app.css)과 스크립트(ui.js, toolsview.js)를 그대로 끼워 넣고 가짜 자료만 쓴다(따로 베끼지 않는다).
다시 만들기: python scripts/make_tools_preview.py  (시험이 미리보기가 최신인지 확인한다)
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "ohbuba" / "gateway" / "web" / "static"
OUT = ROOT / "reports" / "tools-screen" / "preview.html"


def _tool(name: str, desc: str, risk: str = "읽기", access: str = "읽기 전용") -> dict:
    return {"name": name, "description": desc, "access": access, "risk": risk}


FAKE = {
    "local": True,
    "builtin": {"count": 0, "groups": [
        {"kind": "파일", "tools": [_tool("files_read", "파일 내용을 읽는다(가짜 자료)."), _tool("files_list", "폴더의 파일 목록을 본다."),
                                  _tool("files_search", "파일에서 글을 찾는다."),
                                  _tool("files_edit", "파일의 일부를 고친다.", "되돌릴 수 있음", "쓰기"),
                                  _tool("files_write", "새 파일을 쓴다.", "되돌릴 수 있음", "쓰기"),
                                  _tool("files_delete", "파일을 지운다.", "되돌릴 수 없음", "쓰기")]},
        {"kind": "셸", "tools": [_tool("shell_run", "명령을 실행한다.", "서버·시스템 명령", "쓰기"),
                                _tool("shell_status", "실행 중인 명령의 상태를 본다.")]},
        {"kind": "git", "tools": [_tool("git_status", "저장소 상태를 본다."), _tool("git_diff", "바뀐 내용을 본다."),
                                  _tool("git_commit", "변경을 기록한다.", "되돌릴 수 있음", "쓰기"),
                                  _tool("git_push", "기록을 원격으로 보낸다.", "외부 전송", "쓰기")]},
        {"kind": "웹", "tools": [_tool("web_search", "웹에서 찾는다.", "외부 전송", "쓰기"), _tool("web_fetch", "주소의 글을 가져온다.", "외부 전송", "쓰기"),
                                _tool("web_cache", "가져온 글을 다시 본다.")]},
        {"kind": "기억", "tools": [_tool("memory_read", "기억을 읽는다."), _tool("memory_write", "기억에 적는다.", "되돌릴 수 있음", "쓰기")]},
        {"kind": "기타", "tools": [_tool("workbench_find", "관련 작업카드를 찾는다."),
                                  _tool("workbench_create", "새 작업카드를 만든다.", "되돌릴 수 있음", "쓰기"),
                                  _tool("workbench_update", "작업카드에 기록한다.", "되돌릴 수 있음", "쓰기"),
                                  _tool("some_unlabeled_tool", "이름으로 그룹을 알 수 없는 도구(기타로 간다).", "분류 없음", "쓰기")]},
    ]},
    "tools": {"count": 3, "enabled": True, "items": [
        {"name": "csv_sum", "state": "사용 중", "description": "표 파일의 열을 더한다(가짜).", "risk": "낮음"},
        {"name": "old_report", "state": "승인 내용과 다름", "mismatch": True, "description": "승인한 뒤 바뀌어서 다시 검토가 필요하다.", "risk": "높음"},
        {"name": "draft_helper", "state": "검토 대기", "description": "", "draft": True}]},
    "skills": {"count": 4, "enabled": True, "items": [
        {"name": "meeting-notes", "state": "사용 중", "origin": "직접 만듦", "description": "회의 메모를 정리하는 순서(가짜)."},
        {"name": "weekly-review", "state": "꺼짐", "origin": "직접 만듦", "description": "주간 정리 순서."},
        {"name": "imported-checklist", "state": "사용 중", "origin": "가져옴", "description": "가져온 점검표 스킬."},
        {"name": "a-very-long-skill-name-that-keeps-going-and-going-to-test-ellipsis-in-the-row-layout",
         "state": "사용 중", "origin": "가져옴",
         "description": "아주 긴 설명 " * 20}]},
    "apps": {"label": "외부 앱", "count": 1, "enabled": True, "items": [
        {"name": "sample-app", "state": "켜짐", "mismatch": False, "version": "1.0.0", "description": "sample-package · 도구: app_sample_echo"}]},
}
FAKE["builtin"]["count"] = sum(len(g["tools"]) for g in FAKE["builtin"]["groups"])


def build() -> str:
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    ui = (STATIC / "ui.js").read_text(encoding="utf-8")
    view = (STATIC / "toolsview.js").read_text(encoding="utf-8")
    inner = (
        "<!doctype html><html lang=\"ko\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<style>" + css + "\nbody{margin:0}#box{padding:1rem;max-width:46rem;margin:0 auto}</style></head>"
        "<body class=\"theme-light\"><div id=\"box\"></div><script>" + ui + "</script><script>" + view + "</script>"
        "<script>OhbubaTools.render(document.getElementById('box'), " + json.dumps(FAKE, ensure_ascii=False) + ");</script></body></html>"
    )
    inner_js = json.dumps(inner, ensure_ascii=False).replace("</", "<\\/")
    return (
        "<!doctype html><html lang=\"ko\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<title>연결된 도구 화면 미리보기(가짜 자료)</title>"
        "<style>body{font-family:system-ui,sans-serif;margin:0;background:#eee;color:#222}.bar{display:flex;gap:.5rem;flex-wrap:wrap;align-items:center;padding:.6rem 1rem;background:#fff;border-bottom:1px solid #ccc}"
        ".bar button{padding:.35rem .8rem;border:1px solid #999;border-radius:8px;background:#fff;cursor:pointer}.bar button[aria-pressed=true]{background:#2457d6;color:#fff;border-color:#2457d6}"
        "iframe{display:block;margin:1rem auto;border:1px solid #bbb;background:#fff;width:100%;height:80vh}.note{font-size:.85em;color:#555}</style></head><body>"
        "<div class=\"bar\"><b>미리보기(가짜 자료)</b><span>화면색</span>"
        "<button type=\"button\" data-theme=\"theme-light\" aria-pressed=\"true\">밝게</button><button type=\"button\" data-theme=\"theme-dark\" aria-pressed=\"false\">어둡게</button>"
        "<span>폭</span><button type=\"button\" data-w=\"100%\" aria-pressed=\"true\">넓게</button><button type=\"button\" data-w=\"375px\" aria-pressed=\"false\">폰(375px)</button>"
        "<span class=\"note\">서버와 이어지지 않고, 외부 주소를 쓰지 않습니다.</span></div>"
        "<iframe id=\"f\" title=\"연결된 도구 화면\"></iframe>"
        "<script>var INNER=" + inner_js + ";var f=document.getElementById('f');f.srcdoc=INNER;var theme='theme-light';"
        "function setTheme(){try{f.contentDocument.body.className=theme}catch(e){}}f.addEventListener('load',setTheme);"
        "document.querySelectorAll('[data-theme]').forEach(function(b){b.onclick=function(){theme=b.dataset.theme;setTheme();"
        "document.querySelectorAll('[data-theme]').forEach(function(x){x.setAttribute('aria-pressed',String(x===b))})}});"
        "document.querySelectorAll('[data-w]').forEach(function(b){b.onclick=function(){f.style.width=b.dataset.w;"
        "document.querySelectorAll('[data-w]').forEach(function(x){x.setAttribute('aria-pressed',String(x===b))})}});</script></body></html>"
    )


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build(), encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
