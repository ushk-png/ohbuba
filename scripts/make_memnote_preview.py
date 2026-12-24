"""기억 저장 알림 줄("기억 저장됨 · 취소 · 내용")의 접힘·펼침 정적 미리보기: reports/weather-memnote/preview.html.

실제 화면의 스타일(app.css)을 그대로 끼우고 가짜 문장만 쓴다. 펼친 내용이 여러 줄이어도 앞의 글이 위쪽에 붙어 있어야 한다.
다시 만들기: python scripts/make_memnote_preview.py  (시험이 미리보기가 최신인지 확인한다)
"""

from __future__ import annotations

from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "ohbuba" / "gateway" / "web" / "static"
OUT = ROOT / "reports" / "weather-memnote" / "preview.html"

DETAIL = "가짜 기억: 사용자는 가짜 도시에 산다. 이 문장은 일부러 길게 써서, 펼쳤을 때 좁은 칸 안에서 여러 줄로 나뉘는 모양을 보게 한다."


def _note(opened: bool) -> str:
    attr = " open" if opened else ""
    return ('<div class="mem-note"><span>기억 저장됨</span><span> · </span><button type="button" class="link">취소</button>'
            f'<details class="mem-detail"{attr}><summary> 내용</summary><div class="hint">{escape(DETAIL)}</div></details></div>')


def _panel(title: str, opened: bool, cls: str = "") -> str:
    return f'<section class="pv {cls}"><h2>{title}</h2>{_note(opened)}</section>'


def build() -> str:
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>기억 저장 알림 줄 미리보기(가짜 자료)</title>
<style>{css}
.pv{{border:1px solid var(--line);border-radius:12px;padding:1rem;margin:1rem;max-width:22rem;background:var(--bg);color:var(--fg)}}
.pv.narrow{{max-width:15rem}}body{{display:block;height:auto;overflow:auto}}
</style></head><body class="theme-light">
<p style="padding:1rem">기억 저장 알림 줄의 가짜 자료입니다(저장되지 않음). 접힘 / 펼침. 펼쳐도 "기억 저장됨 · 취소"가 첫 줄에 붙어 있어야 합니다.</p>
{_panel("접힘", False)}
{_panel("펼침", True)}
{_panel("펼침(좁은 화면)", True, "narrow")}
</body></html>
"""


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build(), encoding="utf-8")
    print("wrote", OUT.relative_to(ROOT))
