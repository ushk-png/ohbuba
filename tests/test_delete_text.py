"""2F-58 PR 2: 삭제를 설명하는 글이 실제 동작(2F-27: 휴지통 이동, 카드 없음)과 맞는다."""

from __future__ import annotations

from pathlib import Path

from ohbuba.tools.base import load_description

ROOT = Path(__file__).resolve().parents[1]


def test_the_delete_tool_description_tells_about_the_trash_and_not_about_a_card_every_time():
    text = load_description("files_delete")
    assert "휴지통" in text and "/휴지통 복원" in text and "영구 삭제하지 않고" in text
    assert "매번" not in text and "항상 개별 승인" not in text


def test_the_system_prompt_no_longer_says_that_deleting_takes_a_card():
    text = (ROOT / "src/ohbuba/prompts/system.md").read_text(encoding="utf-8")
    assert "푸시, 삭제, 위험한 명령" not in text


def test_the_documents_state_the_exception():
    assert "파일 삭제는 카드 없이 휴지통으로" in (ROOT / "docs/approvals.md").read_text(encoding="utf-8")
    assert "파일 삭제는 어부바 휴지통으로 옮기는 경우와 어부바가 만든 파일을 지우는 경우에는 카드 없이 진행한다" in (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
