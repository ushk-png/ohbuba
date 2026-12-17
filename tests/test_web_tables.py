"""웹 답변의 표: `| --- |` 줄이 있는 마크다운 표를 안전한 HTML 표로 바꾼다. 인라인 스타일은 쓰지 않는다(CSP)."""

from __future__ import annotations

from ohbuba.gateway.web.markdown import to_html


def test_table_becomes_an_html_table_with_alignment_classes():
    html = to_html("앞 글\n\n| 파일 | 크기 | 비고 |\n| :--- | ---: | :--: |\n| `a.txt` | 1 KB | **새것** |\n| b.txt | 2 KB |\n뒤 글")
    assert '<div class="table"><table><thead><tr><th>파일</th><th class="al-r">크기</th><th class="al-c">비고</th></tr></thead>' in html
    assert '<tr><td><code>a.txt</code></td><td class="al-r">1 KB</td><td class="al-c"><strong>새것</strong></td></tr>' in html
    assert '<tr><td>b.txt</td><td class="al-r">2 KB</td><td class="al-c"></td></tr>' in html  # 모자란 칸은 빈 칸
    assert html.startswith("<p>앞 글</p>") and html.endswith("<p>뒤 글</p>") and "style=" not in html


def test_table_cells_are_escaped_and_escaped_pipes_stay_in_the_cell():
    html = to_html("| a | b |\n|---|---|\n| <img src=x onerror=1> | x \\| y |\n| [링크](javascript:alert(1)) | 2 | 3 |")
    assert "<img" not in html and "&lt;img" in html and "href=" not in html
    assert "<td>x | y</td>" in html and html.count("<td>") == 4  # 넘는 칸은 버린다


def test_a_table_without_outer_pipes_also_works():
    assert "<th>a</th>" in to_html("a | b\n--- | ---\n1 | 2")


def test_pipes_without_a_divider_line_stay_as_text():
    for text in ("| 그냥 | 글 |", "ls | grep a\n다음 줄", "a | b\n---", "| a | b |\n| c | d |", "```\n| a |\n|---|\n```"):
        assert "<table>" not in to_html(text), text
    assert "<p>| a | b |<br>| --- |</p>" == to_html("| a | b |\n| --- |")  # 칸 수가 다르면 표가 아니다
