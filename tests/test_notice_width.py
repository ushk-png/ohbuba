"""재시작 알림이 좁은 폭에서도 글자가 세로로 쌓이지 않게 최소 폭을 둔다."""

import pathlib


def test_notice_keeps_a_minimum_width_so_text_never_stacks_vertically():
    css = pathlib.Path("src/ohbuba/gateway/web/static/app.css").read_text(encoding="utf-8")
    rule = next(line for line in css.splitlines() if line.startswith(".notice{"))
    assert "min-width:min(16rem,100%)" in rule and "width:fit-content" in rule


# 빈 대화(홈) 화면에서 #chat은 최대 48rem 상자인데, 기본 #chat 좌우 여백은 화면 폭 기준 %라서
# 넓은 화면에서는 여백이 상자를 다 먹어 글자 칸이 0이 된다. 홈 규칙이 좌우 여백을 고정값으로 덮어야 한다.
def _home_chat_side_padding(css):
    """홈 화면 #chat 규칙이 정한 좌우 여백. 정하지 않았으면 None(기본 % 여백이 그대로 쓰인다)."""
    rule = next(line for line in css.splitlines() if line.startswith(".stage.is-home>#chat{"))
    body = rule[rule.index("{") + 1:rule.index("}")]
    decls = dict(d.split(":", 1) for d in body.split(";") if ":" in d)
    if "padding" in decls:
        parts = decls["padding"].split()
        return parts[1] if len(parts) > 1 else parts[0]
    return decls.get("padding-left")


def test_home_chat_side_padding_is_fixed_so_restart_notice_is_not_squeezed():
    css = pathlib.Path("src/ohbuba/gateway/web/static/app.css").read_text(encoding="utf-8")
    side = _home_chat_side_padding(css)
    assert side is not None and "%" not in side and "calc" not in side


def test_home_chat_side_padding_check_catches_the_old_rule():
    old = ".stage.is-home>#chat{order:0;overflow:visible;padding-top:0;padding-bottom:0}"
    assert _home_chat_side_padding(old) is None
    assert _home_chat_side_padding(".stage.is-home>#chat{padding:0 1rem}") == "1rem"
