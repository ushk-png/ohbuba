"""모델 출력의 마크다운을 안전한 HTML로 바꾼다.

모든 글자는 먼저 이스케이프한다. 만드는 태그는 정해진 몇 가지뿐이라 스크립트, iframe, 이벤트 속성이 들어갈 길이 없다.
링크는 http(s)만 `rel="noopener noreferrer" target="_blank"`로 열고, 이미지는 불러오지 않고 글자로만 보여 준다.
"""

from __future__ import annotations

import html
import re
from urllib.parse import urlsplit

from ohbuba.kernel.exit import RECEIPT_LEAD, TOOLS_UNVERIFIED_NOTE, UNVERIFIED_NOTE
from ohbuba.safety.gate import MODE_HINT_TEXT, NON_GIT_SHELL_NOTE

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


# --- 인용: 본문에는 번호만 두고 원문과 출처는 답 끝의 접힌 목록에 모은다. 저장·검사되는 답 글은 바꾸지 않는다 ---
_CITE_OPEN, _CITE_SOURCE = "「인용:", " | 출처: "
_CITE_MARK = re.compile("\x01(\\d+)\x01")
_CITE_ONLY_LINE = re.compile("(?:[-*+]|\\d+[.)])?[\\s.,;·]*(?:\x01\\d+\x01[\\s.,;·]*)+")


def _take_cites(text: str) -> tuple[str, list[tuple[str, str]]]:
    """「인용: 문장 | 출처: 주소」를 번호 표시로 바꾸고 (문장, 출처) 목록을 낸다. 코드 안과 닫히지 않은 표기는 그대로 둔다.

    괄호를 찾는 규칙은 완료 검사(checks/judges.py)와 같다: 인용문 안의 「 」 때문에 일찍 닫지 않는다.
    """
    cites: list[tuple[str, str]] = []

    def take(chunk: str) -> str:
        out: list[str] = []
        last = 0
        start = chunk.find(_CITE_OPEN)
        while start != -1:
            after = start + len(_CITE_OPEN)
            nxt = chunk.find(_CITE_OPEN, after)
            limit = nxt if nxt != -1 else len(chunk)
            sep = chunk.find(_CITE_SOURCE, after, limit)
            end = chunk.find("」", sep + len(_CITE_SOURCE) if sep != -1 else after, limit)
            in_code = chunk.count("`", chunk.rfind("\n", 0, start) + 1, start) % 2 == 1
            if end != -1 and not in_code:
                body = " ".join(chunk[after:end].split())
                quote, found, source = body.rpartition(_CITE_SOURCE)
                cite = (quote.strip(), source.strip()) if found else (body, "")
                if cite[0]:
                    if cite not in cites:
                        cites.append(cite)
                    out.append(chunk[last:start] + f"\x01{cites.index(cite) + 1}\x01")
                    last = end + 1
            start = nxt
        out.append(chunk[last:])
        return "".join(out)

    parts: list[str] = []
    plain: list[str] = []
    in_fence = False
    for line in text.replace("\x01", "").split("\n"):
        if _FENCE.match(line.strip()) or (in_fence and line.strip().startswith("```")):
            if not in_fence and plain:
                parts.append(take("\n".join(plain)))
                plain = []
            parts.append(line)
            in_fence = not in_fence
        elif in_fence:
            parts.append(line)
        else:
            plain.append(line)
    if plain:
        parts.append(take("\n".join(plain)))
    return "\n".join(parts), cites


def _cite_list(cites: list[tuple[str, str]]) -> str:
    rows: list[str] = []
    hosts: list[str] = []
    for n, (quote, source) in enumerate(cites, 1):
        shown = ""
        if _SAFE_URL.match(source):
            parts = urlsplit(source)
            if parts.hostname and parts.hostname not in hosts:
                hosts.append(parts.hostname)
            note = '<span class="link-host"> (긴 주소)</span>' if len(parts.query) > LONG_QUERY else ""
            shown = f'<a href="{esc(source)}" rel="noopener noreferrer" target="_blank">{esc(source)}</a>{note}'
        elif source:
            shown = esc(source)
        rows.append(f'<li data-cite="{n}"><span class="cite-n">[{n}]</span> <span class="cite-quote">{esc(quote)}</span>'
                    + (f'<span class="cite-source">{shown}</span>' if shown else "") + "</li>")
    where = ", ".join(hosts[:2]) + (f" 외 {len(hosts) - 2}곳" if len(hosts) > 2 else "")
    title = f"근거 {len(cites)}개" + (f" · {where}" if where else "")
    return f'<details class="cites"><summary>{esc(title)}</summary><ul>{"".join(rows)}</ul></details>'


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
    out = _CITE_MARK.sub(lambda m: f'<sup class="cite-ref"><button type="button" data-cite="{m.group(1)}" '
                                   f'aria-label="근거 {m.group(1)} 보기">[{m.group(1)}]</button></sup>', out)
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


# 영수증이 없는 답(예약 실행, 읽기만 한 턴)에도 코드가 붙일 수 있는 알림 줄의 시작. 글자 크기만 줄이고 접거나 숨기지 않는다
_NOTE_LEADS = (RECEIPT_LEAD, "보안 거부(", "만든 파일: ", "파일 그대로 내보내기 필요(", "부산물(컴파일", "같은 종류를 ",
               "덮어쓰기 전에 git이 추적하지 않는", "이 폴더는 git 저장소가 아니라서 새로 만든", "휴지통으로 옮기지 못해 지우지 않고",
               NON_GIT_SHELL_NOTE, MODE_HINT_TEXT[:20])


def to_html(text: str) -> str:
    text, cites = _take_cites(text.replace("\r\n", "\n"))
    lines = _join_display_math(text.split("\n"))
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

    listed = False

    def add_cites() -> None:
        nonlocal listed
        if cites and not listed:
            out.append(_cite_list(cites))
            listed = True

    # 영수증 줄 뒤는 모두 코드가 붙인 부가 정보다(exit.finish의 순서). 본문이 같은 말을 적어도 마지막 것부터만 본다
    tail = next((n for n in range(len(lines) - 1, -1, -1) if lines[n].strip().startswith(RECEIPT_LEAD)), len(lines))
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
        if _CITE_ONLY_LINE.fullmatch(stripped):  # 번호만 남는 줄은 그리지 않는다(아래 목록에 있다)
            i += 1
            continue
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
        elif (stripped.startswith(_NOTE_LEADS) or stripped in (UNVERIFIED_NOTE, TOOLS_UNVERIFIED_NOTE)
              or (i > tail and not (heading or bullet or number))):
            flush_para()
            close_list()
            add_cites()  # 근거 목록은 본문 바로 아래, 코드가 붙인 참조 줄 위에 둔다
            out.append('<p class="meta-line">' + _inline(stripped) + "</p>")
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
    add_cites()
    return "\n".join(out)
