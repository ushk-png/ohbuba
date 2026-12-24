"""웹 답변의 인용: 본문에는 번호만 두고 원문·출처는 접힌 목록으로, 코드가 붙인 참조 줄은 따로 표시한다."""

from __future__ import annotations

from ohbuba.gateway.web.markdown import to_html
from ohbuba.kernel.exit import RECEIPT_LEAD, UNVERIFIED_NOTE

URL = "https://weather.example.com/seoul/"


def test_cites_are_folded_into_a_closed_list_with_numbers_in_the_text():
    out = to_html(f"낮 최고는 1°C입니다. 「인용: High 1°C | 2% | 출처: {URL}」\n맑습니다. 「인용: Clear | 출처: {URL}」")
    body, listed = out.split('<details class="cites">')
    assert "High 1°C" not in body and URL not in body and "「" not in body
    assert body.count('<sup class="cite-ref">') == 2 and 'data-cite="2"' in body
    assert "<details open" not in out and "<summary>근거 2개 · weather.example.com</summary>" in listed
    assert '<span class="cite-quote">High 1°C | 2%</span>' in listed
    assert f'<a href="{URL}" rel="noopener noreferrer" target="_blank">{URL}</a>' in listed


def test_cite_only_lines_leave_no_empty_paragraph_and_repeats_share_a_number():
    cite = f"「인용: Clear | 출처: {URL}」"
    out = to_html(f"맑습니다. {cite}\n\n{cite}\n- {cite}\n「인용: 낮음 | 출처: {URL}」")
    assert out.count("<p>") == 1 and "<li>" not in out  # 번호만 남는 줄은 없다(목록의 li는 data-cite가 있다)
    assert "근거 2개" in out


def test_cite_list_sits_above_the_receipt_and_the_receipt_is_marked():
    out = to_html(f"답 「인용: a | 출처: {URL}」\n\n{UNVERIFIED_NOTE}\n\n{RECEIPT_LEAD}파일 변경 없음")
    assert out.index('class="cites"') < out.index('class="meta-line"')
    assert out.count('<p class="meta-line">') == 2 and f"{RECEIPT_LEAD}파일 변경 없음</p>" in out
    assert "meta-line" not in to_html("이번 작업에서 한 일은 없습니다")


def test_brackets_inside_a_quote_and_file_sources_and_tables():
    out = to_html("「인용: 「こんにちは」라고 적었다 | 출처: notes.txt」")
    assert '<span class="cite-quote">「こんにちは」라고 적었다</span><span class="cite-source">notes.txt</span>' in out
    table = to_html(f"| 날 | 기온 |\n|---|---|\n| 금 | 1°C 「인용: a | b | 출처: {URL}」 |")
    assert table.count("<td>") == 2 and "근거 1개" in table


def test_cite_text_is_escaped_and_unsafe_sources_are_not_links():
    out = to_html('「인용: <img src=x onerror=1> | 출처: javascript:alert(1)」')
    assert "<img" not in out and "&lt;img" in out and "href=" not in out


def test_code_and_unclosed_cites_stay_as_written():
    for text in ("`「인용: a」` 형식입니다", "```\n「인용: a | 출처: b」\n```", "「인용: 닫히지 않음", "인용 없는 답"):
        assert "cite" not in to_html(text), text
