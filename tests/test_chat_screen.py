"""대화창 화면 개선: 카드 종류별 띠 색, 위험 카드의 [허용] 색, 글꼴 파일과 CSP."""

import re
from pathlib import Path

from ohbuba.gateway.web import server
from test_web import authed, rig  # noqa: F401  (fixture)

STATIC = Path(server.__file__).parent / "static"
CSS = (STATIC / "app.css").read_text(encoding="utf-8")
APP_JS = (STATIC / "app.js").read_text(encoding="utf-8")


def card_color_errors(css: str) -> list[str]:
    """카드 종류별 띠·[허용] 색이 정한 값과 다르면 무엇이 다른지 돌려준다(빈 목록이면 통과)."""
    root = css[css.index(":root{--card-shadow:"):].split("}", 1)[0]
    values = dict(re.findall(r"(--[\w-]+):([^;{}]+)", root))
    errors = [f"{name}={values.get(name)}" for name, want in
              (("--ask-band", "#E6D096"), ("--card-high-band", "#D39A91"), ("--auto-band", "#8D96BA"), ("--card-high-fill", "#A4443B"))
              if values.get(name) != want]
    rules = re.sub(r"/\*.*?\*/", "", css, flags=re.S)

    def last(selector: str, prop: str) -> str:
        found = [m for body in re.findall(r"(?:^|\n)" + re.escape(selector) + r"[^{}\n]*\{([^}]*)\}", rules)
                 for m in re.findall(r"(?:^|;)" + prop + r":([^;]+)", body)]
        return found[-1] if found else ""

    for selector, prop, want in (("#chat>.card", "border-left", "4px solid var(--ask-band)"),
                                 ("#chat>.card.high", "border-left-color", "var(--card-high-band)"),
                                 ("#chat>.card.auto-card", "border-left-color", "var(--auto-band)")):
        if selector == "#chat>.card":
            bodies = re.findall(r"(?:^|\n)#chat>\.card\{([^}]*)\}", rules)
            got = re.findall(r"border-left:([^;]+)", bodies[-1])[-1] if bodies else ""
        else:
            got = last(selector, prop)
        if got != want:
            errors.append(f"{selector}: {got}")
    fills = [sel for sel, body in re.findall(r"([^{}\n]+)\{([^}]*)\}", rules) if "var(--card-high-fill)" in body]
    if not fills or any(not s.startswith(".card.high .actions .ok") for s in fills):
        errors.append(f"붉은 채움 대상: {fills}")
    return errors


def test_card_bands_and_high_risk_allow_button_use_the_fixed_colors():
    assert card_color_errors(CSS) == []
    for old, new in (("--ask-band:#E6D096", "--ask-band:#93BFA7"),
                     ("#chat>.card.high{border-left-color:var(--card-high-band)}", "#chat>.card.high{border-left-color:var(--ask-band)}"),
                     (".card.high .actions .ok,.card.high", ".card .actions .ok,.card.high"),
                     ("--auto-band:#8D96BA", "--auto-band:#15803d")):
        assert old in CSS
        assert card_color_errors(CSS.replace(old, new, 1)), new


def test_old_blue_and_navy_are_gone():
    for color in ("#2457d6", "#1a2f6b"):
        assert color not in CSS.lower()


def test_font_is_served_with_its_license_and_csp_only_gained_font_src(authed):  # noqa: F811
    resp, body = authed.req("GET", "/fonts/PretendardVariable.woff2")
    assert resp.status == 200 and resp.getheader("Content-Type") == "font/woff2" and body[:4] == b"wOF2"
    assert "SIL OPEN FONT LICENSE Version 1.1" in (STATIC / "fonts" / "LICENSE.txt").read_text(encoding="utf-8")
    assert resp.getheader("Content-Security-Policy") == (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; font-src 'self'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    assert 'src:url("/fonts/PretendardVariable.woff2")' in CSS and "font-display:swap" in CSS


def test_a_missing_font_file_is_a_404_and_the_page_still_loads(authed, monkeypatch):  # noqa: F811
    real = server._static

    def gone(name):
        if name.startswith("fonts/"):
            raise FileNotFoundError(name)
        return real(name)

    monkeypatch.setattr(server, "_static", gone)
    assert authed.req("GET", "/fonts/PretendardVariable.woff2")[0].status == 404
    assert authed.req("GET", "/")[0].status == 200


def test_answer_footer_order_and_labels():
    foot = APP_JS[APP_JS.index("function messageActions(node, body, steps)"):APP_JS.index("// A2 6.5:")]
    order = [foot.index(x) for x in ('bar.appendChild(steps)', 'iconAct("copy", "복사"', 'iconAct("again", "다시 만들기"',
                                     'setAttribute("aria-label", "더 보기")', '"파일로 저장"', 'bar.appendChild(more)')]
    assert order == sorted(order)
    assert 'yes = el("button", "ok", "허용")' in APP_JS
