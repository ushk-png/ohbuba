"""대화 목록의 "실행 중" 표시와 채널 이름표(2F-51 PR-3)의 정적 미리보기: reports/session-step1/preview.html.

실제 화면의 스타일(app.css)을 그대로 끼우고 가짜 대화만 쓴다. 밝게·어둡게·좁은 화면.
다시 만들기: python scripts/make_session_preview.py  (시험이 미리보기가 최신인지 확인한다)
"""

from __future__ import annotations

from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "ohbuba" / "gateway" / "web" / "static"
OUT = ROOT / "reports" / "session-step1" / "preview.html"

PATHS = {
    "web": "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18",
    "telegram": "M21 4 3 11l6 2 2 6 3-4 5 3z",
    "schedule": "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7v5l3 2",
    "cli": "M4 6h16v12H4zM8 10l3 2-3 2M13 15h3",
}
NAMES = {"web": "웹", "telegram": "Telegram", "schedule": "예약", "cli": "CLI"}
STATES = {"running": "실행 중", "approval": "승인 대기", "error": "오류로 끝남"}
# (제목, 상태, 채널, 지금 대화인가) — 모두 가짜 자료
ITEMS = [
    ("가짜 작업: 보고서 정리", "running", ["web", "telegram"], True),
    ("가짜 질문: 일정 확인", "approval", ["web"], False),
    ("가짜 대화: 폴더 정리", "", ["telegram"], False),
    ("가짜 예약: 아침 요약", "", ["schedule"], False),
    ("가짜 대화: 아주 아주 아주 긴 제목이라 줄임표로 잘리는 모양을 보는 용도", "error", ["cli", "web"], False),
    ("가짜 대화: 채널 기록 없음", "", [], False),
]


def _chip(channel: str) -> str:
    svg = (f'<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" '
           f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="{PATHS[channel]}"/></svg>')
    return f'<span class="sb-chan">{svg}{NAMES[channel]}</span>'


def _row(title: str, state: str, channels: list[str], current: bool) -> str:
    chip = f'<span class="sb-state {state}">{STATES[state]}</span>' if state else ""
    chans = '<span class="sb-chans">' + "".join(_chip(c) for c in channels) + "</span>" if channels else " · 기록 채널 없음"
    dot = f'<span class="sb-dot {state}"></span>'
    return (f'<div class="sb-item"><button type="button" class="sb-row{" current" if current else ""}">'
            f'<span class="sb-title">{dot}{escape(title)}</span><span class="sb-sub">{chip}10:00{chans}</span></button></div>')


def _panel(title: str, cls: str = "") -> str:
    rows = "".join(_row(*it) for it in ITEMS)
    note = '<p class="hint" role="status">작업 중이라 새 대화를 시작할 수 없어요. 중지한 뒤 다시 눌러 주세요.</p>'
    return f'<section class="pv {cls}"><h2>{title}</h2>{note}<div class="sb-list">{rows}</div></section>'


def build() -> str:
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>대화 목록 표시 미리보기(가짜 자료)</title>
<style>{css}
.pv{{border:1px solid var(--line);border-radius:12px;padding:1rem;margin:1rem;max-width:22rem;background:var(--bg);color:var(--fg)}}
.pv.narrow{{max-width:15rem}}body{{display:block;height:auto;overflow:auto}}
</style></head><body class="theme-light">
<p style="padding:1rem">대화 목록 모양만 보이는 가짜 자료입니다(저장되지 않음). 밝게 / 어둡게 / 좁은 화면.</p>
{_panel("밝게")}
<div class="theme-dark" style="background:#111">{_panel("어둡게")}</div>
{_panel("좁은 화면", "narrow")}
</body></html>
"""


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build(), encoding="utf-8")
    print("wrote", OUT.relative_to(ROOT))
