"""화면 전체의 위험(빨강)·정상(초록) 색을 새 디자인 톤으로 낮춘 값이 지켜진다: 옛 원색이 app.css에 남지 않고,
글자·버튼 대비가 4.5:1 이상이다(밝은·어두운 테마)."""

from __future__ import annotations

import re
from pathlib import Path

CSS = (Path(__file__).resolve().parents[1] / "src" / "ohbuba" / "gateway" / "web" / "static" / "app.css").read_text(encoding="utf-8")
OLD = ("#b91c1c", "#15803d", "rgba(185,28,28", "rgb(185,28,28", "#f28b82", "#6fcf8a", "rgba(242,139,130", "rgba(111,207,138")


def _lum(h: str) -> float:
    h = h.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4  # noqa: E731
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def ratio(a: str, b: str) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _vars(prefix: str) -> dict[str, str]:
    """`:root{...}`(밝은) 또는 `body.theme-dark{...}`(어두운) 한 줄의 --이름: 값."""
    line = next(ln for ln in CSS.splitlines() if ln.startswith(prefix))
    found = re.findall(r"--([a-z-]+):(#[0-9A-Fa-f]{3,6})\b", line)
    return {k: ("#" + "".join(c * 2 for c in v[1:]) if len(v) == 4 else v) for k, v in found}  # #fff → #ffffff


def test_old_primary_colors_are_gone():
    compact = CSS.replace(" ", "").lower()
    assert [o for o in OLD if o.replace(" ", "").lower() in compact] == []


def test_new_values_are_in_place():
    light, dark = _vars(":root"), _vars("body.theme-dark")
    assert (light["danger"], light["ok"]) == ("#A4443B", "#2F6B4F")
    assert (dark["danger"], dark["ok"]) == ("#F0A59C", "#8FD0AF")
    assert "rgba(164,68,59,.12)" in CSS


def test_the_system_dark_block_matches_the_dark_theme():
    system = next(ln for ln in CSS.splitlines() if ln.startswith("@media (prefers-color-scheme:dark){body.theme-system{--bg"))
    dark = _vars("body.theme-dark")
    assert f"--danger:{dark['danger']}" in system and f"--ok:{dark['ok']}" in system


def test_contrast_is_at_least_4_5_in_both_themes():
    for vars_ in (_vars(":root"), _vars("body.theme-dark")):
        for fg in ("danger", "ok"):
            for bg in ("bg", "card", "side"):
                assert ratio(vars_[fg], vars_[bg]) >= 4.5, (fg, bg)
        assert ratio(vars_["danger-fg"], vars_["danger"]) >= 4.5  # 위험 버튼의 글자

