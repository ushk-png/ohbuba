"""완료 검사의 판정 함수. 등록 전에 정답·오답 예로 확인한다."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ohbuba.checks.registry import CheckRegistry

_SOURCE_SEP = " | 출처: "
_CITE_OPEN = "「인용:"
_FOOTNOTE = re.compile(r"\[\^[^\]]+\]")

_PAGE_URL = "https://docs.example.com/page"

_SOURCE = (
    "알파 문장은 파일에 있다. "
    "베타 문장은 파일에 있다. "
    "감마 문장은 파일에 있다. "
    "델타 문장은 파일에 있다. "
    "엡실론 문장은 파일에 있다."
)


@dataclass(frozen=True)
class ScopeInput:
    changed: tuple[str, ...]
    forbidden: tuple[str, ...]
    allowed: tuple[str, ...]


@dataclass(frozen=True)
class CommandInput:
    """required가 아니면 돌리지 않아도 통과. required인데 못 돌리거나 실패하면 실패."""

    required: bool
    ran: bool
    ok: bool
    summary: str = ""


@dataclass(frozen=True)
class CitationInput:
    answer: str
    sources: tuple[str, ...]  # 이번 턴에 읽은 파일 산출물
    pages: tuple[tuple[str, str], ...] = ()  # 이번 턴에 web_fetch로 연 페이지: (주소, 모델에게 보여 준 부분)


def _norm(path: str) -> str:
    """구분자를 `/`로 맞추고 앞의 `./`만 지운다(`.github`처럼 점으로 시작하는 이름은 그대로 둔다)."""
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def _under(path: str, rule: str) -> bool:
    path, rule = _norm(path), _norm(rule).strip("/")
    return path == rule or path.startswith(rule + "/")


def judge_scope(item: ScopeInput) -> str | None:
    for path in item.changed:
        for rule in item.forbidden:
            if rule and _under(path, rule):
                return f"금지된 경로를 바꿨습니다: {path}"
    if item.allowed and item.changed:
        for path in item.changed:
            if not any(_under(path, rule) for rule in item.allowed):
                return f"허용 범위 밖을 바꿨습니다: {path}"
    return None


def judge_command(item: CommandInput) -> str | None:
    if not item.required:
        return None
    if not item.ran:
        return item.summary or "지정된 검사를 실행하지 못했습니다."
    if not item.ok:
        return item.summary or "검사가 실패했습니다."
    return None


def _normalize_url(url: str) -> str:
    from ohbuba.tools.web_fetch import normalize_url  # 웹 도구와 같은 비교 규칙을 쓴다

    return normalize_url(url)


def _split_cite(cite: str) -> tuple[str, str | None]:
    """「인용: 문장 | 출처: 주소」 → (문장, 주소). 출처가 없으면 주소는 None."""
    if _SOURCE_SEP in cite:
        text, url = cite.rsplit(_SOURCE_SEP, 1)
        if "://" not in url:  # 첨부 파일 출처(파일명 쪽/시트): 파일 근거와 같은 규칙으로 문장만 확인한다
            return text.strip(), None
        return text.strip(), url.strip()
    return cite.strip(), None


def judge_citations(item: CitationInput) -> str | None:
    """인용 검사.

    - 파일 근거: 「인용: 문장」. 이번 턴에 읽은 파일 산출물에 문장이 그대로 있어야 한다.
    - 웹 근거: 「인용: 문장 | 출처: 주소」. 그 주소를 이번 턴에 web_fetch로 열었고, 문장이 그 페이지에서
      모델에게 보여 준 부분에 그대로 있어야 한다. 검색 결과의 요약이나 발췌는 근거가 아니다.
    - 이번 턴에 읽은 산출물(파일, 페이지)이 없으면 출처 없는 인용 규칙은 적용하지 않는다(해당 없음).
      읽은 산출물이 있으면 인용이 하나 이상 있어야 하고 모두 실제로 찾아져야 한다.
    """
    cites = [_split_cite(body) for body, closed in _cite_bodies(item.answer) if closed and body]
    pages = {_normalize_url(url): text for url, text in item.pages}
    read_something = bool(item.sources) or bool(pages)
    if not read_something:
        for _text, url in cites:  # 주소가 붙은 웹 근거는 열어 본 페이지가 없으면 근거가 아니다
            if url:
                return f"이번 턴에 web_fetch로 열지 않은 주소의 인용: {url}. 검색 결과만으로는 근거가 되지 않습니다."
        return None
    if _FOOTNOTE.search(item.answer):
        return "모델이 만든 각주는 근거가 아닙니다."
    if not cites:
        return (
            "주장에 붙은 인용이 없습니다. 파일은 「인용: 원문」, 웹 페이지는 「인용: 원문 | 출처: 주소」 형식으로 "
            "읽은 문장을 붙이세요."
        )
    blob = "\n".join(item.sources)
    for text, url in cites:
        if not text:
            return "비어 있는 인용이 있습니다."
        if url:
            key = _normalize_url(url)
            if key not in pages:
                return (
                    f"이번 턴에 web_fetch로 열지 않은 주소의 인용: {url}. "
                    "그 페이지를 web_fetch로 연 뒤 보여 준 부분에서 인용하세요."
                )
            if text not in pages[key]:
                return f"그 페이지에서 보여 준 부분에 없는 인용: {text} (출처: {url})"
        elif text not in blob:
            if any(text in page for page in pages.values()):
                return f"웹 페이지에서 찾은 문장은 출처 주소가 필요합니다: {text}"
            return f"읽은 산출물에서 찾지 못한 인용: {text}"
    return None


def _cite_bodies(answer: str) -> list[tuple[str, bool]]:
    """답 속 「인용: …」의 안쪽 글과 닫혔는지. 인용문 안의 「 」(일본어 따옴표 등)는 닫는 괄호로 보지 않는다:
    다음 인용이 시작되기 전에 ` | 출처: `가 있으면 닫는 괄호는 그 뒤에서 찾는다."""
    out: list[tuple[str, bool]] = []
    start = answer.find(_CITE_OPEN)
    while start != -1:
        after = start + len(_CITE_OPEN)
        nxt = answer.find(_CITE_OPEN, after)
        limit = nxt if nxt != -1 else len(answer)
        sep = answer.find(_SOURCE_SEP, after, limit)
        end = answer.find("」", sep + len(_SOURCE_SEP) if sep != -1 else after)
        closed = end != -1
        out.append((answer[after:end if closed else limit].strip(), closed))
        start = nxt
    return out


def judge_citation_format(answer: str) -> str | None:
    """`「인용:`으로 시작하는 표기는 모두 「인용: 문장 | 출처: 주소」 형식이어야 한다. 인용을 쓰지 않은 답은 대상이 아니다."""
    bad: list[str] = []
    for body, closed in _cite_bodies(answer):
        ok = closed and _SOURCE_SEP.strip() in body
        if ok:
            text, source = body.rsplit(_SOURCE_SEP.strip(), 1)
            ok = bool(text.strip().rstrip("|").strip()) and bool(source.strip())
        if not ok:
            bad.append(body[:40] or "(빈 인용)")
    if not bad:
        return None
    shown = "; ".join(f"「인용: {b}…」" for b in bad[:3])
    return (
        f"인용 형식 오류: 출처 누락 {len(bad)}건. 모든 인용은 「인용: 문장 | 출처: 주소(또는 파일 경로)」 형식이어야 합니다. "
        f"틀린 인용: {shown}"
    )


def judge_web_citations(item: CitationInput) -> str | None:
    """주소가 붙은 인용만 본다: 그 주소를 이번 턴에 web_fetch로 열었고 문장이 보여 준 부분에 그대로 있어야 한다.

    인용을 요구하지 않고, 주소 없는 인용(파일 근거)도 보지 않는다. 코더 프로필의 답과 이번 턴에 쓴 문서에 쓴다.
    """
    pages = {_normalize_url(url): text for url, text in item.pages}
    for text, url in (_split_cite(body) for body, closed in _cite_bodies(item.answer) if closed and body):
        if not url:
            continue
        key = _normalize_url(url)
        if key not in pages:
            return (
                f"이번 턴에 web_fetch로 열지 않은 주소의 인용: {url}. "
                "그 페이지를 web_fetch로 연 뒤 보여 준 부분에서 인용하세요. 검색 결과만으로는 근거가 되지 않습니다."
            )
        if not text or text not in pages[key]:
            return f"그 페이지에서 보여 준 부분에 없는 인용: {text} (출처: {url})"
    return None


def builtin_registry() -> CheckRegistry:
    registry = CheckRegistry()
    registry.register(
        "scope",
        judge_scope,
        good=(
            ScopeInput((), ("config",), ()),
            ScopeInput(("src/a.py",), ("config",), ("src",)),
        ),
        bad=(
            ScopeInput(("config/a.py",), ("config",), ()),
            ScopeInput(("other/a.py",), (), ("src",)),
        ),
    )
    registry.register(
        "command",
        judge_command,
        good=(
            CommandInput(False, False, False, ""),
            CommandInput(True, True, True, "통과"),
        ),
        bad=(
            CommandInput(True, True, False, "실패"),
            CommandInput(True, False, False, "지정된 테스트가 없습니다."),
        ),
    )
    sentences = [
        "알파 문장은 파일에 있다.",
        "베타 문장은 파일에 있다.",
        "감마 문장은 파일에 있다.",
        "델타 문장은 파일에 있다.",
        "엡실론 문장은 파일에 있다.",
    ]
    registry.register(
        "citations",
        judge_citations,
        good=(
            *(CitationInput(f"결과입니다. 「인용: {s}」", (_SOURCE,)) for s in sentences),
            CitationInput("2+2는 4입니다.", ()),  # 읽은 산출물이 없으면 해당 없음
            CitationInput("각주만 있습니다.[^1]", ()),  # 읽은 것이 없으면 인용 규칙 자체가 적용되지 않는다
            CitationInput(f"「인용: {sentences[0]}」 「인용: {sentences[1]}」", (_SOURCE,)),
            # 웹 근거: 이번 턴에 연 페이지의 보여 준 부분에 문장이 있고 주소가 맞다
            CitationInput(f"「인용: {sentences[0]} | 출처: {_PAGE_URL}」", (), ((_PAGE_URL, _SOURCE),)),
            CitationInput(f"「인용: {sentences[1]} | 출처: 보고서.docx 2쪽」", (_SOURCE,)),  # 첨부 파일 출처
            CitationInput(f"「인용: {sentences[2]} | 출처: {_PAGE_URL}/#frag」", (), ((_PAGE_URL, _SOURCE),)),
            CitationInput(f"「인용: {sentences[4]} | 출처: HTTPS://Docs.Example.com/page/」", (), ((_PAGE_URL, _SOURCE),)),
        ),
        bad=(
            CitationInput("근거 없이 단정합니다.", (_SOURCE,)),
            CitationInput("「인용: 없는 문장입니다.」", (_SOURCE,)),
            CitationInput("각주만 있습니다.[^1]", (_SOURCE,)),
            CitationInput(f"「인용: {sentences[0]}」 [^1]: 내가 만든 각주", (_SOURCE,)),
            CitationInput("「인용: 오메가 문장은 파일에 있다.」", (_SOURCE,)),
            CitationInput(f"「인용: {sentences[0]}」 「인용: 오메가 문장은 파일에 있다.」", (_SOURCE,)),  # 하나라도 없으면 실패
            CitationInput("", (_SOURCE,)),
            # 웹 근거 오답: 열지 않은 주소, 열었지만 문장이 없음, 검색 발췌만 있고 연 페이지가 없음, 주소 없이 웹 문장 인용
            CitationInput(f"「인용: {sentences[0]} | 출처: https://other.example.com/x」", (), ((_PAGE_URL, _SOURCE),)),
            CitationInput(f"「인용: 오메가 문장은 파일에 있다. | 출처: {_PAGE_URL}」", (), ((_PAGE_URL, _SOURCE),)),
            CitationInput(f"「인용: {sentences[1]} | 출처: {_PAGE_URL}」", ()),
            CitationInput(f"「인용: {sentences[1]}」", (), ((_PAGE_URL, _SOURCE),)),
            CitationInput("웹에서 찾았습니다.", (), ((_PAGE_URL, _SOURCE),)),
            CitationInput("「인용: 오메가 문장은 파일에 있다. | 출처: 보고서.docx 2쪽」", (_SOURCE,)),  # 첨부에 없는 문장
        ),
    )
    registry.register(
        "web_citations",
        judge_web_citations,
        good=(
            CitationInput("인용이 없는 답입니다.", ()),
            CitationInput("「인용: 파일에만 있는 문장」", ()),  # 주소 없는 인용은 보지 않는다
            CitationInput(f"「인용: {sentences[0]} | 출처: {_PAGE_URL}」", (), ((_PAGE_URL, _SOURCE),)),
            CitationInput(f"「인용: {sentences[1]} | 출처: 보고서.docx 2쪽」", ()),
        ),
        bad=(
            CitationInput(f"「인용: {sentences[0]} | 출처: https://other.example.com/x」", (), ((_PAGE_URL, _SOURCE),)),
            CitationInput(f"「인용: {sentences[1]} | 출처: {_PAGE_URL}」", ()),  # 열지 않은 페이지
            CitationInput(f"「인용: 오메가 문장은 파일에 있다. | 출처: {_PAGE_URL}」", (), ((_PAGE_URL, _SOURCE),)),
            CitationInput(f"「인용: {sentences[0]} | 출처: {_PAGE_URL}」 「인용: 오메가. | 출처: {_PAGE_URL}」", (),
                          ((_PAGE_URL, _SOURCE),)),  # 하나라도 없으면 실패
        ),
    )
    registry.register(
        "citation_format",
        judge_citation_format,
        good=(
            "인용이 없는 답입니다.",
            f"「인용: {sentences[0]} | 출처: docs/a.md」",
            f"「인용: {sentences[0]} | 출처: {_PAGE_URL}」 그리고 「인용: {sentences[1]} | 출처: 보고서.docx 2쪽」",
        ),
        bad=(
            f"「인용: {sentences[0]}」",
            f"「인용: {sentences[0]} | 출처:」",
            f"「인용: {sentences[0]} | 출처:   」",
            "「인용: | 출처: docs/a.md」",
            f"「인용: {sentences[0]} | 출처: docs/a.md」 「인용: {sentences[1]}」",  # 일부만 틀려도 실패
            f"「인용: {sentences[0]} | 출처: docs/a.md",  # 닫히지 않음
        ),
    )
    return registry


BUILTIN = builtin_registry()
