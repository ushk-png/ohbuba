"""모델 출력의 마크다운을 안전한 HTML로 바꾼다.

모든 글자는 먼저 이스케이프한다. 만드는 태그는 정해진 몇 가지뿐이라 스크립트, iframe, 이벤트 속성이 들어갈 길이 없다.
링크는 http(s)만 `rel="noopener noreferrer" target="_blank"`로 열고, 이미지는 불러오지 않고 글자로만 보여 준다.
"""

from __future__ import annotations

import html
import re
from urllib.parse import urlsplit

_FENCE = re.compile(r"^```\s*([A-Za-z0-9_+\-]*)\s*$")
_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]*)[^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)[^)]*\)")
_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_ITALIC = re.compile(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])")
_SAFE_URL = re.compile(r"^https?://[^\s\"'<>`]+$", re.I)
_PIPE = re.compile(r"(?<!\\)\|")  # \| 는 칸 안의 글자다
_DIVIDER_CELL = re.compile(r"^:?-+:?$")

# --- 수식: 라이브러리 없이 자주 쓰는 LaTeX만 읽기 좋은 글자로 바꾼다(\frac, 위·아래 첨자, 그리스 글자 등) ---
_SUP_O, _SUP_C, _SUB_O, _SUB_C = "\ue000", "\ue001", "\ue002", "\ue003"
_MATH_SYMBOLS = {
    "cdot": "·", "times": "×", "div": "÷", "pm": "±", "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "ne": "≠", "neq": "≠",
    "approx": "≈", "infty": "∞", "sum": "Σ", "prod": "Π", "int": "∫", "sqrt": "√", "to": "→", "rightarrow": "→",
    "Rightarrow": "⇒", "leftarrow": "←", "in": "∈", "notin": "∉", "subset": "⊂", "cup": "∪", "cap": "∩", "ldots": "…",
    "dots": "…", "cdots": "⋯", "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "theta": "θ",
    "lambda": "λ", "mu": "μ", "pi": "π", "sigma": "σ", "phi": "φ", "omega": "ω", "Delta": "Δ", "Sigma": "Σ",
    "Omega": "Ω", "ln": "ln", "log": "log", "sin": "sin", "cos": "cos", "tan": "tan", "lim": "lim", "max": "max",
    "min": "min", "binom": "C", "mid": "|", "quad": " ", "qquad": "  ", "left": "", "right": "", "displaystyle": "",
}
_MATH_ARG = r"(?:\{([^{}]*)\}|([^\s{}\\]))"


LONG_QUERY = 80  # 이보다 긴 쿼리는 데이터를 실었을 수 있어 "긴 주소"로 표시한다


def _math(src: str) -> str:
    """LaTeX 한 덩어리를 읽을 수 있는 글자로 바꾼다. 모르는 명령은 이름만 남긴다. 결과는 이스케이프 전 글자다."""
    out = src
    for _ in range(4):  # 중첩된 \frac, \sqrt를 안쪽부터 푼다
        out = re.sub(r"\\d?frac\s*" + _MATH_ARG + r"\s*" + _MATH_ARG,
                     lambda m: f"({m.group(1) or m.group(2)})/({m.group(3) or m.group(4)})", out)
        out = re.sub(r"\\sqrt\s*" + _MATH_ARG, lambda m: f"√({m.group(1) or m.group(2)})", out)
    out = re.sub(r"\\(?:text|mathrm|mathbf|operatorname)\s*\{([^{}]*)\}", r"\1", out)
    out = re.sub(r"\\([A-Za-z]+)", lambda m: _MATH_SYMBOLS.get(m.group(1), m.group(1)), out)
    out = out.replace("\\,", " ").replace("\\;", " ").replace("\\!", "").replace("\\ ", " ")
    out = re.sub(r"\^\s*\{([^{}]*)\}", lambda m: _SUP_O + m.group(1) + _SUP_C, out)
    out = re.sub(r"\^\s*([A-Za-z0-9+\-])", lambda m: _SUP_O + m.group(1) + _SUP_C, out)
    out = re.sub(r"_\s*\{([^{}]*)\}", lambda m: _SUB_O + m.group(1) + _SUB_C, out)
    out = re.sub(r"_\s*([A-Za-z0-9])", lambda m: _SUB_O + m.group(1) + _SUB_C, out)
    return out.replace("{", "").replace("}", "")


_MATH_SPAN = re.compile(r"\\\((.+?)\\\)|\$\$(.+?)\$\$|\\\[(.+?)\\\]", re.S)


def _with_math(text: str) -> str:
    return _MATH_SPAN.sub(lambda m: _math(m.group(1) or m.group(2) or m.group(3)), text)


def _join_display_math(lines: list[str]) -> list[str]:
    """여러 줄에 걸친 \\[ … \\] 와 $$ … $$ 를 한 줄로 합친다(코드 블록 안은 건드리지 않는다)."""
    out: list[str] = []
    in_fence = False
    i = 0
    while i < len(lines):
        line = lines[i]
        if _FENCE.match(line.strip()):
            in_fence = not in_fence
        opener = line.strip()[:2] if not in_fence else ""
        closer = {"\\[": "\\]", "$$": "$$"}.get(opener)
        if closer and closer not in line.strip()[2:]:
            j = i + 1
            while j < len(lines) and closer not in lines[j] and j - i < 12:
                j += 1
            if j < len(lines) and closer in lines[j]:
                out.append(" ".join(part.strip() for part in lines[i:j + 1]))
                i = j + 1
                continue
        out.append(line)
        i += 1
    return out


# --- 코드 색칠: 파이썬·자바스크립트·셸만, 주석·글자열·숫자·예약어 ---
_KEYWORDS = {
    "py": "and as assert async await break class continue def del elif else except finally for from global if import in is "
          "lambda nonlocal not or pass raise return try while with yield None True False",
    "js": "async await break case catch class const continue default else export extends finally for function if import "
          "in instanceof let new null return switch this throw try typeof undefined var while yield true false",
    "sh": "if then else elif fi for while do done case esac function in echo cd export",
}
_LANG_KIND = {"python": "py", "py": "py", "javascript": "js", "js": "js", "ts": "js", "typescript": "js", "jsx": "js",
              "bash": "sh", "sh": "sh", "shell": "sh", "zsh": "sh"}


def _highlight(code: str, lang: str) -> str:
    kind = _LANG_KIND.get(lang.lower())
    if kind is None:
        return esc(code)
    comment = r"//[^\n]*|/\*.*?\*/" if kind == "js" else r"#[^\n]*"
    words = "|".join(sorted(_KEYWORDS[kind].split(), key=len, reverse=True))
    pattern = re.compile(
        rf"(?P<c>{comment})|(?P<s>\"\"\".*?\"\"\"|\'\'\'.*?\'\'\'|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`[^`]*`)"
        rf"|(?P<n>\b\d+(?:\.\d+)?\b)|(?P<k>\b(?:{words})\b)", re.S)
    parts: list[str] = []
    last = 0
    for m in pattern.finditer(code):
        parts.append(esc(code[last:m.start()]))
        css = {"c": "tk-c", "s": "tk-s", "n": "tk-n", "k": "tk-k"}[m.lastgroup or "k"]
        parts.append(f'<span class="{css}">{esc(m.group(0))}</span>')
        last = m.end()
    parts.append(esc(code[last:]))
    return "".join(parts)



def esc(text: str) -> str:
    return html.escape(text, quote=True)


def _inline(text: str) -> str:
    """한 줄 안의 서식. 입력은 이스케이프 전의 원문이다."""
    holders: list[str] = []

    def hold(markup: str) -> str:
        holders.append(markup)
        return f"\x00{len(holders) - 1}\x00"

    text = text.replace("\x00", "")
    for marker in (_SUP_O, _SUP_C, _SUB_O, _SUB_C):
        text = text.replace(marker, "")
    text = _CODE.sub(lambda m: hold(f"<code>{esc(m.group(1))}</code>"), text)
    # 이미지는 자동으로 불러오지 않는다(주소에 데이터를 실어 밖으로 보내는 유출 방지). 글자로만 보여 준다.
    text = _IMAGE.sub(lambda m: hold(f'<span class="img-link">[이미지: {esc(m.group(1))}] {esc(m.group(2))}</span>'),
                      text)

    def link(m: re.Match[str]) -> str:
        label, url = m.group(1), m.group(2)
        if _SAFE_URL.match(url):  # 라벨만 보이면 주소가 숨는다: 호스트를 옆에 보이고, 쿼리가 길면 표시한다(점검 A S11)
            parts = urlsplit(url)
            note = parts.hostname or ""
            if len(parts.query) > LONG_QUERY:
                note += " · 긴 주소"
            return hold(f'<a href="{esc(url)}" rel="noopener noreferrer" target="_blank">{esc(label)}</a>'
                        f'<span class="link-host"> ({esc(note)})</span>')
        return hold(esc(f"{label} ({url})"))  # javascript:, data: 같은 주소는 링크로 만들지 않는다

    text = _LINK.sub(link, text)
    out = esc(_with_math(text))
    out = _BOLD.sub(r"<strong>\1</strong>", out)
    out = _ITALIC.sub(r"<em>\1</em>", out)
    out = out.replace(_SUP_O, "<sup>").replace(_SUP_C, "</sup>").replace(_SUB_O, "<sub>").replace(_SUB_C, "</sub>")
    return re.sub("\x00(\\d+)\x00", lambda m: holders[int(m.group(1))], out)


def _cells(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    return [c.strip().replace("\\|", "|") for c in _PIPE.split(body)]


def _aligns(head: str, divider: str) -> list[str] | None:
    """머리 줄 다음이 `---` 구분 줄이고 칸 수가 같으면 칸별 정렬 속성, 아니면 None(표가 아님)."""
    if not _PIPE.search(head) or not _PIPE.search(divider):
        return None
    cells = _cells(divider)
    if len(cells) != len(_cells(head)) or not all(_DIVIDER_CELL.match(c) for c in cells):
        return None
    # 인라인 스타일은 CSP가 막으므로 class로 둔다
    return [' class="al-c"' if c[0] == c[-1] == ":" else ' class="al-r"' if c[-1] == ":" else "" for c in cells]


def _row(tag: str, line: str, aligns: list[str]) -> str:
    cells = (_cells(line) + [""] * len(aligns))[: len(aligns)]
    return "<tr>" + "".join(f"<{tag}{a}>{_inline(c)}</{tag}>" for c, a in zip(cells, aligns, strict=True)) + "</tr>"


def to_html(text: str) -> str:
    lines = _join_display_math(text.replace("\r\n", "\n").split("\n"))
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
                       f"<pre><code>{_highlight(chr(10).join(code), fence.group(1))}</code></pre></div>")
            i += 1
            continue
        stripped = line.strip()
        aligns = _aligns(stripped, lines[i + 1]) if i + 1 < len(lines) else None
        if aligns is not None:
            flush_para()
            close_list()
            head = _row("th", stripped, aligns)
            rows: list[str] = []
            i += 2
            while i < len(lines) and _PIPE.search(lines[i]):
                rows.append(_row("td", lines[i], aligns))
                i += 1
            out.append(f'<div class="table"><table><thead>{head}</thead><tbody>{"".join(rows)}</tbody></table></div>')
            continue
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
