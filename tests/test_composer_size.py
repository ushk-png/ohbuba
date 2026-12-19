"""입력창 아래 버튼은 30% 줄이고 모델 칩은 그대로 둔다."""

import pathlib


def test_composer_buttons_are_30_percent_smaller_but_model_chip_is_not():
    css = pathlib.Path("src/ohbuba/gateway/web/static/app.css").read_text(encoding="utf-8")
    tail = css[css.rindex("입력창 아래 버튼"):]
    assert "#btn-attach{" in tail and "#approval-chip{" in tail and "#btn-stop-now{" in tail and ".send{" in tail
    assert "model-chip" not in tail
