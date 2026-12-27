"""답 화면: 평가는 확인 값과 함께 보내고, 작업 기록은 접되 실패는 남기며, 입력창 위 파일 상자는 없다."""

from __future__ import annotations

from pathlib import Path

import ohbuba.gateway.web

STATIC = Path(ohbuba.gateway.web.__file__).parent / "static"
JS = (STATIC / "app.js").read_text(encoding="utf-8")


def test_rating_is_sent_with_the_confirmation_value():
    assert 'connectPost("/api/rating"' in JS
    assert 'api("/api/rating"' not in JS  # 확인 값 없이 보내면 서버가 거절한다


def test_files_box_is_not_pinned_above_the_input():
    assert "files-bar" not in (STATIC / "index.html").read_text(encoding="utf-8")


def test_failed_work_lines_are_not_folded():
    fold = JS[JS.index("function foldWork"):JS.index("function answerText")]
    assert "실패 [1-9]|시간 초과|실행하지 않음" in fold
    assert "보안 거부" not in JS[JS.index("var WORK_LINE"):JS.index("function workLog")]
