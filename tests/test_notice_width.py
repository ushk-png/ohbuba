"""재시작 알림이 좁은 폭에서도 글자가 세로로 쌓이지 않게 최소 폭을 둔다."""

import pathlib


def test_notice_keeps_a_minimum_width_so_text_never_stacks_vertically():
    css = pathlib.Path("src/ohbuba/gateway/web/static/app.css").read_text(encoding="utf-8")
    rule = next(line for line in css.splitlines() if line.startswith(".notice{"))
    assert "min-width:min(16rem,100%)" in rule and "width:fit-content" in rule
