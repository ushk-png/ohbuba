"""기본 설정 화면(2F-50 PR-3)의 정적 미리보기 한 파일: reports/settings-simplify/preview.html.

실제 화면의 스타일(app.css)을 그대로 끼워 넣고 가짜 값만 쓴다(자료는 이 파일 안에 있다). 밝게·어둡게·좁은 화면을 한 번에 보인다.
다시 만들기: python scripts/make_settings_preview.py  (시험이 미리보기가 최신인지 확인한다)
"""

from __future__ import annotations

from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "ohbuba" / "gateway" / "web" / "static"
OUT = ROOT / "reports" / "settings-simplify" / "preview.html"

# (이름, 설명, 뜻 한 줄, 값 표시, 기본값과 다른가)
BASIC = [
    ("승인 방식", "어떤 일을 하기 전에 물어볼지 정해요.", "중간 위험부터 물어봐요.", "중간 위험부터", False),
    ("하루 예산", "하루에 쓸 수 있는 돈의 한도예요.", "하루 80달러까지 쓰고 멈춰요.", "80", True),
    ("한 번 작업 최대 시간", "한 번 작업이 너무 오래 걸리지 않게 해요.", "한 번 작업은 길어져도 90분을 넘기지 않아요.", "90", False),
    ("한 번 작업 비용 한도", "한 번 작업에 쓸 수 있는 돈의 한도예요.", "한 번 작업이 15달러를 넘으면 멈춰요.", "15", False),
    ("한도에 닿을 때", "한도에 닿았을 때 얼마나 더 해서 마칠지 정해요.", "한도에 닿아도 진전이 있으면 보통만큼 더 해서 마쳐요.", "2", False),
    ("기억 저장", "대화에서 알게 된 것을 기억할지 정해요.", "기억을 저장하기 전에 물어봐요.", "저장 전에 묻기", False),
    ("화면 색", "화면을 밝게 또는 어둡게 보여요.", "기기 설정에 맞춰 밝거나 어둡게 보여요.", "기기에 맞춤", False),
    ("Telegram 연결", "휴대폰에서 어부바와 대화해요.", "연결되어 있어요(가짜 자료).", "켜짐", False),
]
ADV = [
    ("승인 요청 보관 시간(분)", "approvals.card_ttl_min", "승인 카드를 얼마나 오래 둘지 정해요.", "limit", "30"),
    ("한 작업의 승인 건수 상한", "approvals.max_approvals_per_task", "한 작업에서 승인을 묻는 최대 횟수예요.", "security", "30"),
    ("계획 검토", "supervisor.plan_check.enabled", "일을 시작하기 전에 계획을 한 번 더 살펴요.", "security", "꺼짐"),
    ("도구 출력 색인", "memory.index_tool_output", "쓰이는 곳이 없어 기본값으로 고정돼 있어요.", "fixed", "꺼짐"),
]


def _basic() -> str:
    rows = []
    for name, desc, meaning, value, changed in BASIC:
        tags = '<div class="set-tags"><span class="ui-chip warn">기본값과 달라요</span><button type="button" class="small">기본값으로</button></div>' if changed else ""
        rows.append(f'<div class="set-row field short"><div class="set-name">{escape(name)}</div><div class="hint">{escape(desc)}</div>'
                    f'<div class="set-meaning">{escape(meaning)}</div>{tags}<div class="set-ctl">{escape(value)}</div></div>')
    return "".join(rows)


def _adv() -> str:
    rows = []
    for name, key, desc, kind, value in ADV:
        tags = ""
        if kind == "fixed":
            tags = '<div class="set-tags"><span class="ui-chip off">고정(바꿀 수 없음)</span></div>'
        elif kind == "security":
            tags = '<div class="set-tags"><span class="ui-chip warn">보안 설정: 바꿀 때 한 번 더 확인해요</span></div>'
        rows.append(f'<div class="set-row field short"><div class="set-name">{escape(name)}</div><div class="hint">{escape(desc)}</div>{tags}'
                    f'<div>{escape(value)}</div><div class="key-name">{escape(key)}</div></div>')
    return "".join(rows)


CARD = ('<div class="set-confirm" role="group" aria-label="설정 변경 확인"><div class="set-name">이 설정을 바꿀까요?</div>'
        '<div class="set-confirm-line">계획 검토: 꺼짐 → 켜짐</div>'
        '<div class="hint">보안과 관련된 설정이라 한 번 더 확인해요. 바꾸면 위 값으로 바로 저장돼요.</div>'
        '<div class="row"><button type="button" class="primary">바꾸기</button><button type="button">취소</button></div></div>')
SEARCH = ('<div class="tv-search set-search"><input type="search" class="tv-input" value="승인" aria-label="설정 검색">'
          '<button type="button" class="tv-clear" aria-label="검색어 지우기">×</button></div>')


def _panel(cls: str, title: str) -> str:
    return (f'<section class="pv {cls}"><h2>{title}</h2>{SEARCH}<h3>일반</h3>{_basic()}{CARD}'
            f'<details open class="set-adv-group"><summary>고급 설정(검색 결과: 승인)</summary>{_adv()}</details></section>')


def build() -> str:
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>기본 설정 화면 미리보기(가짜 자료)</title>
<style>{css}
.pv{{border:1px solid var(--line);border-radius:12px;padding:1rem;margin:1rem;max-width:44rem;background:var(--bg);color:var(--fg)}}
.pv.narrow{{max-width:22rem}}body{{display:block;height:auto;overflow:auto}}
</style></head><body class="theme-light">
<p style="padding:1rem">설정 화면의 모양만 보이는 가짜 자료입니다(저장되지 않음). 밝게 / 어둡게 / 좁은 화면.</p>
{_panel("", "밝게")}
<div class="theme-dark" style="background:#111">{_panel("", "어둡게")}</div>
{_panel("narrow", "좁은 화면")}
</body></html>
"""


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build(), encoding="utf-8")
    print("wrote", OUT.relative_to(ROOT))
