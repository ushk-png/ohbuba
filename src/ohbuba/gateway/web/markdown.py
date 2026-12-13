"""모델 출력의 마크다운을 안전한 HTML로 바꾼다.

모든 글자는 먼저 이스케이프한다. 만드는 태그는 정해진 몇 가지뿐이라 스크립트, iframe, 이벤트 속성이 들어갈 길이 없다.
링크는 http(s)만 `rel="noopener noreferrer" target="_blank"`로 열고, 이미지는 불러오지 않고 글자로만 보여 준다.
"""

from __future__ import annotations

import html
import re

_FENCE = re.compile(r"^```\s*([A-Za-z0-9_+\-]*)\s*$")
_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]*)[^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)[^)]*\)")
_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_ITALIC = re.compile(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])")
_SAFE_URL = re.compile(r"^https?://[^\s\"'<>`]+$", re.I)


def esc(text: str) -> str:
    return html.escape(text, quote=True)


def _inline(text: str) -> str:
    """한 줄 안의 서식. 입력은 이스케이프 전의 원문이다."""
    holders: list[str] = []

    def hold(markup: str) -> str:
        holders.append(markup)
        return f"\x00{len(holders) - 1}\x00"

    text = text.replace("\x00", "")
    text = _CODE.sub(lambda m: hold(f"<code>{esc(m.group(1))}</code>"), text)
    # 이미지는 자동으로 불러오지 않는다(주소에 데이터를 실어 밖으로 보내는 유출 방지). 글자로만 보여 준다.
    text = _IMAGE.sub(lambda m: hold(f'<span class="img-link">[이미지: {esc(m.group(1))}] {esc(m.group(2))}</span>'),
                      text)

    def link(m: re.Match[str]) -> str:
        label, url = m.group(1), m.group(2)
        if _SAFE_URL.match(url):
            return hold(f'<a href="{esc(url)}" rel="noopener noreferrer" target="_blank">{esc(label)}</a>')
        return hold(esc(f"{label} ({url})"))  # javascript:, data: 같은 주소는 링크로 만들지 않는다

    text = _LINK.sub(link, text)
    out = esc(text)
    out = _BOLD.sub(r"<strong>\1</strong>", out)
    out = _ITALIC.sub(r"<em>\1</em>", out)
    return re.sub("\x00(\\d+)\x00", lambda m: holders[int(m.group(1))], out)


def to_html(text: str) -> str:
    lines = text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    para: list[str] = []
    list_kind: str | None = None

    def flush_para() -> None:
        if para:
            out.append("<p>" + "<br>".join(_inline(p) for p in para) + "</p>")
            para.clear()

    def close_list() -> None:
        nonlocal list_kind
        if list_kind:
            out.append(f"</{list_kind}>")
            list_kind = None

    i = 0
    while i < len(lines):
        line = lines[i]
        fence = _FENCE.match(line.strip())
        if fence:
            flush_para()
            close_list()
            code: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            lang = esc(fence.group(1))
            out.append(f'<div class="code" data-lang="{lang}"><button type="button" class="copy">복사</button>'
                       f"<pre><code>{esc(chr(10).join(code))}</code></pre></div>")
            i += 1
            continue
        stripped = line.strip()
        heading = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        bullet = re.match(r"^[-*+]\s+(.*)$", stripped)
        number = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if not stripped:
            flush_para()
            close_list()
        elif heading:
            flush_para()
            close_list()
            level = len(heading.group(1)) + 2  # h3~h6: 대화 안에서 너무 크지 않게
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
        elif bullet or number:
            flush_para()
            kind = "ul" if bullet else "ol"
            if list_kind != kind:
                close_list()
                out.append(f"<{kind}>")
                list_kind = kind
            out.append("<li>" + _inline((bullet or number).group(1)) + "</li>")  # type: ignore[union-attr]
        elif stripped.startswith(">"):
            flush_para()
            close_list()
            out.append("<blockquote>" + _inline(stripped.lstrip("> ")) + "</blockquote>")
        else:
            close_list()
            para.append(stripped)
        i += 1
    flush_para()
    close_list()
    return "\n".join(out)
