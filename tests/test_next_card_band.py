"""작업창 카드의 왼쪽 색 띠: 상태마다 눈에 보이는 색이 있고, "다음 한 걸음" 카드도 같은 규칙을 따른다."""

from __future__ import annotations

import colorsys
import re

from test_2f5_ui_polish import STATIC_DIR

CSS = (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _saturation(hexcolor: str) -> float:
    r, g, b = (int(hexcolor[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return colorsys.rgb_to_hsv(r, g, b)[1]


def test_every_status_band_has_a_visible_color_in_both_themes():
    bands = re.findall(r"--band-(blocked|doing|waiting|todo|done):(#[0-9A-Fa-f]{6})", CSS)
    assert len(bands) == 15  # 밝은 화면, 어두운 화면, 기기 설정 따름
    assert [(k, c) for k, c in bands if _saturation(c) < 0.15] == []
    assert _saturation("#E1DDD6") < 0.15  # 색이 없어 보였던 옅은 회색은 적발된다


def test_next_step_card_follows_the_same_status_rule():
    assert ".wc-next.wc-focus{border-left-width:4px}" in CSS
    assert not re.search(r"\.wc-next[^{}]*\{[^}]*--band:", CSS)  # 따로 색을 정하지 않는다
