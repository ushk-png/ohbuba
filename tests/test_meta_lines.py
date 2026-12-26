"""답 뒤에 코드가 붙인 부가 정보 줄은 작고 흐린 줄(meta-line)로 그린다. 글은 그대로이고 본문은 건드리지 않는다."""

from __future__ import annotations

import pytest

from ohbuba.gateway.web.markdown import to_html
from ohbuba.kernel.exit import RECEIPT_LEAD

DENIED = "보안 거부(shell_run): 에이전트가 만든 설정·승인·예산·보안 변경 또는 자기 수정이라 하지 않았습니다."


def _meta(html: str) -> list[str]:
    return [part.split("</p>")[0] for part in html.split('<p class="meta-line">')[1:]]


def test_everything_the_code_appends_after_the_receipt_is_small_and_still_readable():
    receipt = RECEIPT_LEAD + "명령 1회(성공 1, 실패 0)"
    html = to_html(f"본문입니다.\n\n{receipt}\n\n{DENIED}\n앞으로 더 붙는 알림")
    assert _meta(html) == [receipt, DENIED, "앞으로 더 붙는 알림"]
    assert html.startswith("<p>본문입니다.</p>") and "<details" not in html


@pytest.mark.parametrize("note", [DENIED, "만든 파일: a.txt / 위치: 작업 폴더"])
def test_known_notes_are_small_without_a_receipt(note):
    assert _meta(to_html(f"본문\n\n{note}\n\n뒤의 본문")) == [note]


@pytest.mark.parametrize("body", ["보안 거부가 무엇인지 설명합니다.", "이번 작업에서 할 일은 다음과 같습니다.", "만든 파일 목록을 알려 주세요."])
def test_answer_text_is_not_shrunk(body):
    assert _meta(to_html(f"{body}\n\n다음 문단")) == []
